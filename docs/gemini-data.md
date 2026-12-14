# Gemini 個股資料讀取與盤後更新規格

2026-12-15，台北時間。本版實作唯讀介面，以下發布時序、信任輪替及正式分支變更均為待核准設計。

## 可直接交給 Stock Analyst 的規則

1. 代號一律用字串。每個分析請求只解析一次 [資料分支 ref](https://api.github.com/repos/Jou-chiang/stock-dashboard/git/ref/heads/data/gemini-pilot)。確認 ref 為 refs/heads/data/gemini-pilot，object.type 為 commit。取 object.sha 的完整 40 碼為 R。R 代表資料發布，不能拿 main、engine_commit、source_commit 或 previous_release 代替。
2. 比對獨立驗收清單。目前 R 只接受 `ff5ed74f5d9d5d86a76d57d26ec598a96c48c036`，品質報告 SHA-256 為 `4886be138cee88b3206f48f1c17a8bca6134213bb3f4d97b8eaf7e88b34439e1`。HEAD 未核准、遭回退或查詢失敗時停止，回報無法取得已核准的目前版本。不得靜默沿用舊快取。
3. 全程使用 `https://raw.githubusercontent.com/Jou-chiang/stock-dashboard/{R}/ai_data/`，先取 quality.json，依原始位元組比對 SHA-256。確認 JSON 完整、快照類型、時效、market_date、as_of、限制、各代號 gate、flags、available、missing、stale、各模組日期與筆數。BLOCK、未知格式、互相矛盾或缺少必要欄位都停止。0050 依 unsupported 回報無核准來源，不取個股檔。
4. 僅讀已列入 stocks 的指定代號。每檔 {code}.json 的原始位元組 SHA-256 必須等於 stocks[code].sha256。核對 code、模組、日期、筆數、缺失、研究狀態與報告。多檔任一失敗不得回傳不完整比較。請求途中即使分支移動也用同一 R。跨請求快取鍵要包含 R 與完整路徑。
5. 先顯示「歷史快照，最新交易日無法確認」，附 R、as_of、資料 URL、各模組日期及限制。historical_only、freshness unknown、market_date null 優先於任何 is_realtime 或報價文字。as_of 是品質評估日。stale=false 只適用當次評估，不能外推到今天。不得將來源檔時間或 Git 時間轉成交易日。
6. A 只引用有值的歷史行情，注明 price_updated。daily 依 last_daily_trade、筆數及未還原價格說明範圍。B 用原 score_updated、交易日推定依據及原始評分，未對齊時禁用。缺 MA60 保留 null。C 用 tdcc_observed，短歷史僅討論已有區間。D 的 draft、unverified 只能描述假設，禁止當作確認估值；redacted 與 missing 分開，未查證事件保持 null。D 不得推翻 B 的排除或風險標記。任何模組資料缺失、過期或不適用都要揭露，不得推估缺值，亦不得把前一期數值嫁接到新日期。
7. Gemini 如無能力取得完整原始位元組及計算雜湊，應透過可信工具執行讀取。不可根據自述的檔案大小或抽樣內容聲稱驗證成功。只靠提示詞無法保證模型遵循。

### 目前可執行的介面

在程式分支以 Python 3.10 以上執行，無第三方依賴，不需要私人憑證。

```sh
python3 -B read_gemini.py 2330 2382 7769 0050
python3 -IB tests/test_read_gemini.py
```

也可在受信任工具中匯入 `read_gemini.read(["2330","2382"])`。CLI 成功才將完整單一 JSON 寫至 stdout，失敗以非零退出。輸出保留 release、quality_url、quality_sha256、source_commit、as_of、限制、unsupported、realtime_allowed=false。stocks 每檔含 url、quality、use、modules。use 的 missing 禁止引用，blocked 不輸出模組，history_only 僅供歷史描述，limited_history_only 需註明樣本不足，stale_history_only 須揭露過期，research_only 僅作研究。flags 可同時存在，必須一併呈現。驗證完成後才從消費端視圖移除 A.data.is_realtime，保留其餘 null。hash 指向原始 Raw，不能拿轉換後輸出重新比對。

現有驗收清單與品質規則只接受這批 12 檔 PARTIAL。未來新批次要在獨立受控位置輪替信任錨。此工具未安裝到 Gemini，無公開服務或排程。

## 正式盤後同步方案

### 目前阻礙

- fetch_prices.yml 目前 cron 為 UTC 工作日 01–06 時每小時四次，排定台北 09:00 至 14:45。fetch_pool_scores.yml 為 UTC 09:00，台北 17:00。排定時間無法證明執行成功，亦無法判定交易日期。
- 兩者都使用 git add -A 及 pull --rebase。既有行情 Run 49316037541 的 head_sha 是更新前的 dfae7c8，輸出為 77e10bd。Commit 未簽章，時間、作者、父節點與差異僅能交叉核對。fetch_tdcc.py 取得日期失敗時可能正常 return，單一代號失敗亦可能缺列。上游綠燈不足以證明完整性。
- fetch_pool_scores.py 可從私人持股來源擴增代號。AI 端僅從固定公開清單及核准路徑取得 12 檔，禁止從其完整輸出反推名單，不同步帳本、成本、Sheets 或研究原文到公開分支。
- 舊 pilot_release.py、price_review.py 和 publish_pilot.py 固定於上一輪核准鏈。PREVIOUS 仍指向 a5ecb36，發布後的基準已是 ff5ed74。舊核准及一次性入口不得重用。既有測試 Workflow 的真實來源步驟仍依舊基準運作，後續觸發可能安全阻擋。本階段未觸發或修改該 Workflow。

### 可驗證交易日

[Shioaji 官方快照文件](https://github.com/Sinotrade/sinotrade.github.io/blob/master/zh/tutor/market_data/snapshot/index.md) 將 snapshots 列為查詢型行情，Python 回傳 ts 為 Unix 時間戳，範例以 ns 解析。現有 fetch_prices.py 只寫 close、reference、固定 is_realtime 與 datetime.now()。建議另存按市場與代號索引的證據檔，保留 SDK 版本、原 ts、單位、來源及收取時刻。先以已知成交核對時區與單位，確認 ts 指快照或最後成交。沒有文件或實測證據不得將快照時間稱為成交時間。

候選官方來源如下。本環境直接查詢兩處行情 API 均收到 403，尚需在允許存取的環境實測回應結構、日期格式及供應延遲。

- [TWSE OpenAPI](https://openapi.twse.com.tw/) 的 [STOCK_DAY_ALL](https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL)，搭配證交所開休市日期與臨時休市公告。
- [TPEx OpenAPI](https://www.tpex.org.tw/openapi/) 的 [上櫃收盤行情](https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes)，搭配櫃買中心開休市與停復牌公告。

先由交易所行事曆及臨時公告判定應有的最近已收盤交易日，再核對該市場實際發布的報表日期、代號、交易狀態、未還原收盤價與量的單位。保留日期原文與轉換規則，民國年僅在官方欄位定義明確時才轉換。按市場分別核對，市場日期不一致時不設共用 market_date。延遲、假日、停牌、無成交及跨日補檔應分開標記。證據不全保持 unknown，證據相互衝突 BLOCK。確認市場日期仍不代表個股 A 已成交。B 需要實際計分輸入的日 K 截點與指紋，C 只認集保觀測日，D 依來源日期、forecast_as_of 及 verified_at 分開。交易日資料不進入原評分公式。

### 最小上游變更，需另外核准 main

1. 在 .github/workflows/fetch_prices.yml、fetch_pool_scores.yml 用明確路徑取代全目錄加入，分別只准 prices.json 及 pool_scores.json、history_data.csv、tdcc_data.json。先審查現有 sheet_scores.csv、sheet_history.csv、sheet_theses.csv 各自用途，既有必要副產品另列逐檔白名單，AI 不讀 CSV 副產品。未核准異動、額外檔案、刪除、重命名、symlink 均停止。未釐清前不直接移除既有網站需要的輸出。
2. 固定核准 Workflow、產生程式及依賴版本。兩個來源共用寫入互斥，禁用自動 rebase。只允許由實際 checkout 的父 SHA 快轉，遠端前進即丟棄候選重新取數。避免等待中的 A 更新取消 B 任務，必要時分開排隊並作漏跑補查。
3. 另外加入只處理證據的受審查步驟，記錄 repo ID、Workflow ID/path/版本、Run ID、Attempt、event、輸入父 SHA、輸出 SHA、Git Tree、實際異動清單、七份輸入 SHA-256、各模組資料日期、完整度與成功狀態。無變更亦產生有驗證結果的 NO CHANGE 證據。由受信工作身分對清單做 GitHub Artifact Attestation 或等效簽署，存於受控位置。輸出 SHA 不可寫回該輸出 Commit 自身。上游需另審 id-token:write、attestations:write，隔離簽署工作與行情憑證；若涉及私有資料，不把原始資料放入證明。
4. AI 唯讀驗證端獨立核對簽署者、受信任版本、repository/ref、Run/Attempt、完成成功、父子鏈、內容雜湊及時間順序。從上次核准來源到目標版本逐筆檢查，中間多次 A 更新也不可略過。只接受已核准路徑與產生者的改動。研究、清單、程式、無法歸屬的合併或重跑須獨立審核。上游若有未驗證異動或證明不足，無人值守路徑 BLOCK。

### 每日盤後時序（建議，Asia/Taipei）

| 時間 | 任務與停止條件 |
|---|---|
| 17:00 | 等既有評分與集保流程。A 盤中不觸發 AI 全量發布。 |
| 18:30 | 候選排程 UTC 10:30，每天檢查一次以涵蓋休市與補檔。核對最近應完成的 A、B 及 TDCC 狀態和官方資料。 |
| 19:00、20:00 | 只重查同批尚在進行或延遲的上游。到期仍無法判定、失敗、缺證明或非預期縮減即 BLOCK，保留前版及原日期。休市若無新資料仍檢查過期狀態。 |
| 所有條件通過後 | 固定一次 main SHA 與前版 R，在臨時目錄產生整批，核對 12 檔與 quality.json，重新檢查 refs 後最多快轉一次。 |

B 未完成時等待，已失敗時停止。若上游證明合法沿用舊 B，保留其輸入日與評分並標 PARTIAL，禁止按新 A 解讀。C 週資料尚未到期且觀測日合法則保留原日，超過現有 8 日門檻標示過期。若應有新週資料卻抓取失敗或漏列即停止。D 草稿不得升級。穩定比較個股內容指紋、政策版本、可用性、缺失、限制、過期與時效轉換，排除純執行時間、流水號、日齡及程式 SHA 漂移。相同即 NO CHANGE，真正過期允許單獨更新品質報告。A 的真實來源更新時間仍是有意義欄位。

### 發布與輪替

- 唯讀工作只用內建短期 GITHUB_TOKEN 的 contents:read、actions:read；驗證證明另評估 attestations:read。不要傳到 Raw、子程序或日誌。每個請求固定 SHA，有限重試 429、限額 403 及暫時性 5xx，尊重 Retry-After 與額度重置。長等待移到下次補查，其他錯誤立即停止。不降級匿名或跳過核准。
- 在獨立受保護的驗收紀錄保存最新成功的 (發布 SHA、quality SHA-256、來源 SHA、來源證明摘要、政策版本、前一筆摘要)。初始值用本文件首段的驗收版本。先取全套前版並逐檔驗證，缺失或分支不一致不得初始化。以來源指紋、政策、前版及品質狀態作冪等鍵，單一發布鎖加伺服器舊 SHA 檢查；若多批競爭，失敗者重新核對，不沿用舊核准。
- 只讓獨立受保護發布工作取得短效 GitHub App 安裝權杖，限定單一 repo、Contents 寫入，拒絕其他 refs 及標籤寫入。Contents 權限無法限定分支，需先建立 Rulesets，保護 main、程式及資料分支、禁止強推及刪除，驗證發布身分無廣泛繞過權限。若不能隔離，保留人工發布或另審資料專用 repo。不得在可被一般 push 修改的工作中暴露寫入權限。
- 只使用前版為唯一父節點的單一 Commit 與 13 個核准路徑。推送後逐一讀取固定 SHA Raw，核對 HTTP 200、JSON、品質、完整 SHA-256、HEAD、父節點及檔案範圍。驗收後才以比較並交換更新獨立信任紀錄。切換空窗讀取器 BLOCK，避免讀入未驗收資料。結果不明先查 HEAD，不盲目重推。若已前進但回讀失敗，凍結自動發布，另經核准後用前版 Tree 建立新的快轉回復 Commit，重新驗收並輪替信任紀錄。
- 尚無可靠簽署時，輸出待審證據、差異清單、完整候選 SHA、品質 SHA、前版及預期目的分支。人工核對外部證據後明確逐批授權，重新驗證全部條件才可執行；無法補足證據則保留前版。receipt 相符本身沒有授權效力。

### 分步落地

1. 程式測試分支先測本讀取器、可信日期樣本、來源簽署與錯誤案例、前版輪替及 NO CHANGE。建立新的唯讀檢查，明確區分舊批次凍結與新版流程。保留舊一次性發布入口的失效保護。
2. 另審正式 fetch_prices.py 的時間戳旁檔、fetch_tdcc.py 的失敗狀態、兩份來源 Workflow 的路徑及簽署步驟。先以影子模式比對來源，觀察休市、延遲及週資料，不改 ABCD 或策略。
3. 再審測試分支的新批次驗證器、可信版本輪替與獨立驗收紀錄。以故障注入測試重播、回退、跨版本、併發及權限不足。先進行真人核准的單批演練。
4. 最後獨立審核分支保護、發布身分和預設分支的新盤後 Workflow。GitHub 的 schedule / workflow_run 需要 Workflow 在預設分支。只有連續唯讀演練通過、來源可驗證及回復演練完成後才開放寫入。

## 第十七階段唯讀操作

在程式分支執行 `python3 -B daily_release.py`。程式只使用 GET、Git 本機讀取與暫存目錄，沒有 push、簽署、排程或信任紀錄寫入入口。讀取器另以 `python3 -B -c 'import daily_release as d; d.reader_check()'` 驗證。既有一次性程式的舊前版限制保持生效，Workflow 將歷史測試和目前 shadow 分開。

- read_gemini 的 as_of 與 quality.stale 是發布當日評估，executed_on 與 current_stale 才是本次請求。跨日若不能證實新鮮，舊 false 轉為 null，過期轉 true。讀取端不應把 null 當 false。
- source_evidence 在既有來源重播時重算 receipt，對照兩個上游 Run 與七份資料。新來源只處理已驗收來源的單一直接子版本，允許價格或評分、日 K、集保組的變更。多次更新、伴隨未核准 CSV、重跑、缺證、重排或指紋衝突一律 BLOCK，需逐筆建立審核鏈。Git 作者與執行時間僅為一致性證據。trusted_signature 固定為 false，沒有任何自動核准路徑。
- release_state 先讀 GitHub ref、Commit、Tree 及全套 Raw，驗收後才比較候選。NO CHANGE 表示已驗收來源重播且資料及限制不變。NEEDS_APPROVAL 表示可審查的變化，仍禁止寫入。BLOCK 非零退出、沒有候選交付。verify_rotation 僅對外部指定的候選進行遠端回讀與前後版本核對，即使驗證通過也只返回證據，不寫信任紀錄。
- market_dates.verify 接受單一市場、單一代號經正規化的證據。交易所報表須事先確認市場、代號、收盤及交易狀態。確認日曆須連續涵蓋所有介入日期。confirmed_close 僅代表模擬或上游已核對的收盤紀錄，不能代表即時行情。probe 只確認官方端點連通性與 Date 欄位形狀，未接入交易所日曆、最後成交時間及價格比對，因此實際模式不提升市場時效。

Gem 最小接入方式是由本機工具執行 read_gemini.py，將本次完整輸出提供給 Gem。若需按需查詢，另審一個具身分驗證及代號白名單的唯讀 HTTPS 介面，後端每次請求僅呼叫一次 read(codes)，無任意 URL、憑證轉送或寫入端點。Gem 若不支援自訂工具，須由外部 Gemini API 應用呼叫此介面，再將結果送入模型。沒有部署服務或變更 Gem。
