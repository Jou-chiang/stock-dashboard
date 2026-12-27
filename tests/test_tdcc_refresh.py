import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import fetch_tdcc as tdcc


DATES = ['20250221', '20250214', '20250207']


def table(date, code='1000', count=15):
    return f'資料日期：{date} 證券代號：{code}' + ''.join(
        f'<tr><td>{i}</td><td>range</td><td>5</td><td>1,235</td><td>1.25</td></tr>'
        for i in range(1, count + 1))


def week(date, value=5):
    return dict(tdcc.parse_week(table(date), '1000', date), over1000_people=value)


def entry(*rows):
    return {'history': list(rows), 'latest': rows[-1]}


class TestRefresh(unittest.TestCase):
    def setUp(self):
        no_sleep = patch.object(tdcc.time, 'sleep')
        no_sleep.start()
        self.addCleanup(no_sleep.stop)

    def test_table(self):
        r = week(DATES[0])
        self.assertEqual((r['over1000_shares'], r['over400_pct'], r['retail_people'], r['retail_pct']),
                         (1235, 5, 40, 10))
        html = table(DATES[0])
        roc = html.replace('20250221', '114年02月21日')
        self.assertEqual(tdcc.parse_week(roc, '1000', DATES[0]), r)
        for invalid in (table(DATES[1]), table(DATES[0], '1001'), table(DATES[0], count=14),
                        html + html, html[html.index('<tr>'):], html.replace('<td>6</td>', '<td>x</td>'), ''):
            with self.subTest(invalid=invalid[:20]), self.assertRaises(ValueError):
                tdcc.parse_week(invalid, '1000', DATES[0])

    def test_menu_is_not_the_result_date(self):
        menu = ('<label>資料日期：</label><select name="scaDate">\n'
                '<option value="20250221">20250221</option>'
                '<option value="20250214" selected>20250214</option></select>')
        self.assertEqual(tdcc.parse_week(menu + table(DATES[1]), '1000', DATES[1]), week(DATES[1]))
        for wrong in [table(DATES[1]), table(DATES[0]).replace('資料日期：20250221', '')]:
            with self.assertRaises(ValueError):
                tdcc.parse_week(menu + wrong, '1000', DATES[0])

    def test_reuse_exact_dates_and_retry_only_missing(self):
        prior = [week('20250131'), week(DATES[2], 1)]
        with patch.object(tdcc.urllib.request, 'build_opener') as build:
            opener = build.return_value
            opener.open.side_effect = [io.BytesIO(b''), io.BytesIO(table(DATES[0]).encode()),
                                       TimeoutError(), io.BytesIO(b''), io.BytesIO(table(DATES[1]).encode())]
            _, rows = tdcc.fetch_stock_tdcc_history('1000', DATES, prior)
        self.assertEqual(build.call_count, 2)
        sent = [tdcc.urllib.parse.parse_qs(c.args[0].data.decode())['scaDate'][0]
                for c in opener.open.call_args_list if c.args[0].data]
        self.assertEqual(sent, [DATES[0], DATES[1], DATES[1]])
        self.assertEqual([r['date'] for r in rows], DATES[::-1])
        self.assertEqual([r['over1000_people_chg'] for r in rows], [0, 4, 0])
        self.assertNotIn('over1000_people_chg', prior[1])

    def test_complete_window_makes_no_stock_requests(self):
        with patch.object(tdcc, 'fetch_dates') as download:
            tdcc.fetch_stock_tdcc_history('1000', DATES, [week(d) for d in DATES])
        download.assert_not_called()

    def test_missing_symbol_probes_latest_only(self):
        with patch.object(tdcc, 'fetch_dates') as download:
            self.assertEqual(tdcc.fetch_stock_tdcc_history('1000', DATES), ('1000', []))
        self.assertEqual([c.args[1] for c in download.call_args_list], [DATES[:1]] * 3)

    def test_no_regression(self):
        old = {'last_updated': DATES[2], 'data': {'1000': entry(week(DATES[2]))}}
        good = {'1000': entry(*(week(d) for d in DATES[::-1]))}
        self.assertTrue(tdcc.intact_window(old, good, DATES, ['1000', '1001']))
        for bad in ({}, {'1000': entry(week(DATES[2]), week(DATES[0]))},
                    {'1000': entry(week(DATES[1]), week(DATES[0]))},
                    {'1000': entry(week(DATES[0]), week(DATES[0]))},
                    {'1000': entry(week(DATES[2]))}):
            self.assertFalse(tdcc.intact_window(old, bad, DATES, ['1000']))

    def test_failed_update_keeps_file_and_reports_symbol(self):
        with tempfile.TemporaryDirectory() as tmp:
            out, pool = Path(tmp)/'out.json', Path(tmp)/'pool.json'
            pool.write_text('[{"code":"1000"}]')
            out.write_text(json.dumps({'last_updated': DATES[1], 'data': {'1000': entry(week(DATES[1]))}}))
            initial = out.read_bytes()
            report = io.StringIO()
            with patch.object(tdcc, 'POOL_FILE', pool), patch.object(tdcc, 'OUTPUT_FILE', out), \
                    patch.object(tdcc, 'get_available_dates', return_value=DATES), \
                    patch.object(tdcc, 'fetch_dates', side_effect=TimeoutError), redirect_stdout(report):
                tdcc.fetch_tdcc()
            self.assertIn('::warning::TDCC', report.getvalue())
            self.assertIn('20250221 TimeoutError 1筆', report.getvalue())
            self.assertIn('1000 缺週 20250221', report.getvalue())
            self.assertEqual(out.read_bytes(), initial)
            with patch.object(tdcc, 'OUTPUT_FILE', out), self.assertRaises(ValueError):
                tdcc.save_snapshot({'bad': float('nan')})
            self.assertEqual(out.read_bytes(), initial)
            self.assertEqual(set(Path(tmp).iterdir()), {out, pool})


if __name__ == '__main__':
    unittest.main()
