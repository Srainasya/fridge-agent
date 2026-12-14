# 冰箱開飯

微型應用程式設計實務期末專題。用家庭的實際庫存、標示日期、份數與忌口來回答「今晚能煮什麼」。食材入庫或烹煮確認後，再試算會反映更新後的庫存。

## 和組員一起開發

專題儲存庫為 [Srainasya/fridge-agent](https://github.com/Srainasya/fridge-agent)。

儲存庫擁有者先將組員的 GitHub 帳號加入協作者。組員接受邀請後，可在 GitHub 儲存庫頁面選擇 **Code → Open with GitHub Desktop**，將專案下載到自己的電腦。

使用終端機下載時，先執行以下命令，再進入專案資料夾。

```powershell
git clone https://github.com/Srainasya/fridge-agent.git
cd fridge-agent
```

第一次執行時，雙擊 **Start_Demo.cmd** 可開啟示範。需要啟用 MAF 的組員，依下方步驟使用 Python 3.12 安裝環境，並從 `.env.example` 建立自己的 `.env`。

用 GitHub Desktop 更新時，先按 **Fetch origin / Pull origin** 取得組員的最新版本。修改完成後，填寫本次修改的簡短說明，按 **Commit**，再按 **Push origin** 上傳。多人同時改同一個功能時，可先用 **Current branch → New branch** 建立自己的分支，推送後按 **Create Pull Request**，讓組員檢查後合併。

使用終端機的組員，可在從 GitHub clone 的專案資料夾依序操作。

```powershell
git switch main
git pull --ff-only
git switch -c feature/my-change
# 編輯並儲存檔案後
git status
git add README.md
# 將 README.md 換成自己這次修改的檔案
git commit -m "Describe the change"
git push -u origin feature/my-change
```

推送後，到 GitHub 儲存庫建立 Pull Request。下一次改其他功能時，從更新過的 `main` 另建新分支。GitHub 分享程式、食譜與示範資料。每個人的模型設定保存在自己的 `.env`，個人冰箱庫存保存在自己的 SQLite 資料庫。需要多人共用同一份即時庫存時，可再部署共用後端。

## 一分鐘打開 Demo

日常使用與 HTTP MCP 展示可雙擊 **Start_App.cmd**，或在已安裝依賴的 Python 3.12 環境執行 `python run_app.py --browser`。程式先啟動並驗證本機食譜 MCP，再以 MAF 模式啟動 8763 網頁。日常庫存保存在 `instance/kitchen.sqlite3`，模型來源由 `.env` 的 `PANTRY_LLM` 決定。可用本機 `PANTRY_PYTHON` 環境變數指定 Python 執行檔。雙擊 `Start_Demo.cmd` 可使用隔離的示範庫存。

需要 Python 3.10 以上。第一次先安裝圖片輸出套件，再於 Windows 雙擊 **Start_Demo.cmd**，或直接啟動：

```powershell
python -m pip install -r requirements-web.txt
python web_demo.py --demo --browser
```

打開 [http://127.0.0.1:8760](http://127.0.0.1:8760)。這個模式會建立獨立的示範庫存。關閉終端機可結束 Demo。日常試用可省略 `--demo`，以空白的家庭庫存開始，後續操作會保存在 `instance/kitchen.sqlite3`。

## 日常操作

- 庫存每列右側的 **⋯** 可編輯名稱、剩餘量、單位、標示日期與位置，也可移除該批庫存。移除保留紀錄，可從最近紀錄或日曆復原。
- 有已過標示日期的批次時，庫存區會提供一鍵移至紀錄；每批都保留個別復原功能。未指定食材時，晚餐建議會考量三天內到期食材，菜卡會標示優先消耗項目。
- 展開 **常備食材補貨提醒** 可調整白飯、雞蛋和食用油的最低庫存量（預設分別為 500 g、6 顆和 500 mL）；低於門檻時會列出補貨差額，帶入一般入庫表單後再確認。
- 展開 **篩選與排序** 可搜尋食材、篩選位置及日期，選擇冷凍優先、冷藏優先、日期、名稱或最近登記順序。瀏覽器會記住偏好。
- 私房菜缺料時，按 **查看做法 → 製作採買圖片**，可下載 PNG、複製清單，或按 **我買回來了（一鍵入庫）** 開啟可調整數量和效期的入庫表單。
- 確認煮完時，若食材批次會剩少量，可選擇順便用完該批；烹煮紀錄仍可撤銷並還原原數量。
- **廚房日曆** 以台北時間記錄每天入庫、烹煮、修改、移除與復原。只顯示實際登記的操作，不把規劃或下載清單當成已購買。
- **家庭食譜本** 可翻閱全部私房菜，包括「海陸空全餐」「媽媽的夕陽鍋」等家庭特色示範食譜。食譜本先供閱讀；實際扣料前仍需用晚餐規劃核對庫存。

「我家的私房菜」首次開啟只顯示招呼與輸入框，送出需求後才產生料理建議。在文字框輸入「今晚兩人吃，想用牛肉，不要雞蛋」，按 Enter 或「傳送」。Shift + Enter 可換行，中文選字時的 Enter 不會傳送。接著說「改成三人份」會沿用上一輪的食材、忌口及補買條件；對話保留文字紀錄，最新建議才顯示可操作的菜卡。原本人數、食材等選單收在輸入框正下方的「調整晚餐條件」。

### 選擇障礙

在專案的 `.env` 加入 `OPENWEATHER_API_KEY=你的金鑰`。首次設定可以把 `.env.example` 複製成 `.env`。設定後重啟網頁，再從上方選單開啟「選擇障礙」。

輸入地區（例如臺北市、桃園或 `Tokyo,JP`），選擇早餐、午餐、晚餐、甜點、點心或飲料。後端以 OpenWeather 地理編碼取得座標，再查詢當地即時天氣。頁面會顯示氣溫、天氣與當地資料時間，並依天氣推薦三種食物。此功能使用同一把 OpenWeather 金鑰取得地點與天氣。金鑰保存在 `.env`，請勿將它上傳到 GitHub 或分享給組員。

## 6 分鐘展示流程

| 時間 | 操作 | 老師看得到的結果 |
|---|---|---|
| 0:00–1:00 | 選兩人份、指定豆腐、最多補買一種，排除雞蛋 | 「阿嬤的金磚小被被」缺 **180 g** 豆腐。庫存中已過標示日期的 200 g 批次仍可查到。 |
| 1:00–2:00 | 點「試用示範收據」，核對後按「確認入庫並規劃晚餐」 | 新增嫩豆腐 300 g 和番茄 200 g。可用豆腐由 120 g 變成 **420 g**，「我家的紅白小火山」變成庫存足夠。 |
| 2:00–3:00 | 輸入「改成三人份，不買」 | 保留豆腐和排除雞蛋。兩人份豆腐 300 g 換算為三人份 450 g，最接近的菜還缺 **30 g 豆腐**。 |
| 3:00–4:30 | 改回「兩人份」。查看我家的紅白小火山，確認煮完，再撤銷 | 依批次用掉 120 g 和 180 g。庫存由 420 g 變成 **120 g**，撤銷後回到 **420 g**。 |
| 4:30–5:15 | 選豆腐或雞胸肉，點「查食譜 API」 | 顯示公開查詢結果與來源。暫時斷線時使用上次成功資料，並標示原取得時間。 |
| 5:15–6:00 | 展開「這次怎麼算」，或切到 DevUI | 展示實際 Workflow 步驟與檔案型 MCP。 |

## 在 VS Code 啟用 MAF 網頁

在專案資料夾開啟 VS Code。建議使用 Python 3.12。選擇 `.venv\Scripts\python.exe` 作為 Python 解譯器。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
.\.venv\Scripts\python.exe run_app.py --browser
```

開啟 [冰箱開飯](http://127.0.0.1:8763)，在「晚餐對話」輸入「兩人份，不吃雞蛋，想用豆腐，最多補買一種」。可在「我的食材」上傳收據、直接修改預覽明細，核對後確認入庫。查詢公開食譜請開啟「食譜」頁面。

### 啟動 Streamlit 聊天介面

安裝 `requirements.txt` 後，用 VS Code 開啟 `fridge-agent` 資料夾。從「執行與偵錯」選擇 **冰箱開飯（Streamlit）** 並按 **F5**。也可雙擊 **Start_Streamlit.cmd**，或在終端機執行下列指令。

```powershell
.\.venv\Scripts\python.exe -m streamlit run streamlit_app.py --server.address 127.0.0.1 --server.port 8501
```

開啟 [Streamlit 聊天介面](http://127.0.0.1:8501)。可用 `/庫存` 查庫存、`/食譜 豆腐` 查公開食譜，或在輸入框附上收據照片或食材 CSV。可在確認入庫前直接編輯表格，也可輸入 `/修正 1 嫩豆腐 300 g`。要練習入庫而使用獨立的示範庫存，可以在啟動前設定 `$env:PANTRY_DEMO='1'`。

設定 Azure 或 Ollama 後，以 `/聊 問題` 取得串流回覆，同一個瀏覽器工作階段會延續對話。`/網搜 豆腐` 可使用 Azure Responses 網搜，需要部署支援網搜工具。

### 以隔離庫存練習 MAF 網頁

若要用隔離的示範庫存練習 MAF，執行下列指令。

```powershell
.\.venv\Scripts\python.exe web_demo.py --demo --maf --browser
```

「試用示範收據」會載入預填明細。上傳照片時，收據 Agent 透過 Azure 或 Ollama 的影像模型讀取原圖。

### 家庭私房菜與公開食譜

上方「我家的私房菜」讀取家庭專用食譜資料，包含特色名稱、家中口味、做法與計量食材；庫存不足時再比對家庭隨手菜，仍保留人數、指定／排除食材、標示日期和補買上限。所有可製作菜色支援確認煮完、依批次扣庫存與撤銷，必要調味料也會列入用量。

下方「找找其他料理」只查詢 [TheMealDB](https://www.themealdb.com/api.php)。課堂示範使用公開教育測試 key `1`，不需個人註冊或付款。中文食材先在內部對應成英文，先依食材查詢；若服務明確回傳空結果，再依菜名補充搜尋並簡短註明。每次最多顯示 12 道，保留命中總數，來源統一放在區塊底部；使用者不會看到英文查詢詞、連線方式、更新時間或逐列重複來源。

菜名與食材優先使用 `data/recipe_zh.json` 的繁體中文詞彙。需要翻譯時，若桌面瀏覽器已有可用的 [Chrome Translator](https://developer.chrome.com/docs/ai/translator-api) 語言包，先使用本機翻譯；否則使用 [MyMemory 公開 GET API](https://mymemory.translated.net/doc/spec.php) 的匿名有限額度。只傳送公開食譜文字，不傳家庭庫存、對話、忌口、金鑰或 email。名稱先翻，完整做法在點開時才翻，成功譯文限量快取 30 日；單段請求不超過 480 UTF-8 bytes，保留原數字，份量只翻譯單位字詞、不換算用量。未取得的翻譯會明示部分原文，詳情可展開原文核對；這項翻譯服務不會增加或替換食譜來源。

後端單次請求時限為 10 秒，暫時的連線失敗或伺服器錯誤會間隔 0.25 秒再重試一次；HTTP MCP 時限為 45 秒。成功的搜尋與完整做法保存在獨立的 `instance/themealdb-cache.sqlite3`，重開程式仍保留。搜尋 6 小時、做法 24 小時內可直接讀取；更新失敗時可使用 30 日內的上次資料，畫面僅簡短提示使用先前結果，原取得時間仍保留在資料中。失敗回應不會覆蓋成功資料，搜尋最多 64 筆、做法 256 筆，與冰箱庫存分開保存。可用 `PANTRY_RECIPE_CACHE` 指定位置。

使用公開教育 key `1` 時，後端暫時無法連線且沒有快取，網頁會改由瀏覽器向同一個 TheMealDB 官方 API 請求，時限 8 秒；不是切換食譜來源。瀏覽器成功取得的搜尋及做法另有限量本機快取，斷線可保留 30 日。私人金鑰、驗證拒絕、額度、權限與憑證錯誤不啟用這項備援，也不會關閉憑證檢查或變更代理設定。第一次查詢、又沒有任何已存資料且兩端都無法連線時，仍會誠實提示無法取得資料。

上方家庭私房菜仍可離線規劃，不會貼成外部 API 結果；公開結果也不直接扣除庫存。

缺料時會列出差額與採買清單；庫存不足、指定與排除條件衝突時，不會宣稱可以立即製作。未知食材不編造烹調方式，改提供其他食材的替代建議，需明確選擇後才變更指定食材。

### 啟用對話與自訂收據辨識

在環境設定選擇 `PANTRY_LLM=azure` 並填入 Azure OpenAI 端點、部署名稱、金鑰與影像部署。如使用一個支援影像的部署，可共用部署名稱。

也可選擇 `PANTRY_LLM=ollama`，在當前電腦啟動 Ollama 與選定模型。範例設定用 Llama 作文字對話、Gemma 作圖片輸入，可替換為已安裝且支援相應功能的模型。

- 從「晚餐對話」輸入規劃條件。模型啟用後，晚餐 Agent 可呼叫 Workflow 試算，後續訊息可沿用前一輪的規劃條件。
- 從「食譜」查詢 TheMealDB，或在模型與食譜 MCP 可用時交給食譜助理搜尋。
- 照片上的包裝數量、實際重量和標示日期都可以在入庫前複核。圖上沒有日期時可依包裝補填。

### 啟用 HTTP MCP 和 DevUI

`Start_App.cmd` 會先呼叫 `mcp_local.py`，透過 MCP initialize 與 tools/list 驗證本機食譜服務，再啟動網頁。也可手動執行 `.\.venv\Scripts\python.exe mcp_local.py start`，並在 `.env` 設定 `PANTRY_RECIPE_MCP_URL=http://127.0.0.1:8765/mcp` 後，啟動 `web_demo.py --maf --port 8763`。搜尋與查看公開做法都會經過 Streamable HTTP MCP 的 `find_public_recipes`／`public_recipe_details`；伺服器未就緒時仍可退回直接 API，後端會保留實際 transport 供開發驗證，使用者介面不顯示技術細節。

這是本機獨立服務之間的 HTTP MCP 呼叫；部署到其他伺服器時，可改成受控的遠端 MCP URL。只有明確的 loopback 連線使用不讀取代理環境的 HTTP client，外部服務保留正常代理與 TLS 驗證。MCP 服務只存取公開食譜，不需要 Azure 模型或模型金鑰。

另開終端機執行 `.\.venv\Scripts\python.exe devui_demo.py`，到 [http://127.0.0.1:8080](http://127.0.0.1:8080) 選「晚餐規劃」。可試用「兩人份，不吃蛋，想用豆腐」或貼入 JSON `{"servings":2,"max_buy":1,"excludes":["雞蛋"],"focus":"豆腐"}`。開啟 Tracing 可看 Workflow 各步驟。這是教室本機開發用途。

## 課堂技術與程式位置

| 技術 | 對應 |
|---|---|
| VS Code、Python | Python 環境與可重現的套件版本 |
| Azure OpenAI、Ollama | `maf_app.py` 的兩種模型來源 |
| 文字生成、影像 | `maf_app.py` 的晚餐與收據辨識 Agent |
| 多輪、函數呼叫 | `talk.py` 的條件延續與晚餐 Agent 的試算工具 |
| 食譜搜尋 | 食譜助理的 MCP 工具與 TheMealDB 公開食譜 API |
| 自建 MCP、遠端 MCP、檔案型 MCP | `mcp_files.py` 的 stdio 與 `mcp_recipes.py` 的 Streamable HTTP |
| 多重 Agent、Workflow | 收據辨識與晚餐規劃 Agent，三步驟規劃流程 |
| Agent Skill | `app_skills/dinner-planning/SKILL.md` 與規則資源 |
| 網頁、DevUI | `web_demo.py`、`web/` 與 `devui_demo.py` |
| Streamlit 對話與串流 | `streamlit_app.py` 與 `Start_Streamlit.cmd` |
| 檔案、狀態持久化 | CSV 匯入、PNG 採買圖片、SQLite 庫存與日曆紀錄 |

## 測試與來源

```powershell
python -m unittest discover -s tests -v
```

案例包含日期批次、克與公斤換算、重複入庫、併發扣料、撤銷、多輪改份數，以及 API 回應和斷線。CSV 用 UTF-8 編碼。必要欄位為食材、數量、單位，日期和位置可以留空。請先用示範資料練習上台流程。

- [Python Dev in VS Code](https://mobiledev.tw/python-dev-in-vs-code/)
- [Intro to MAF](https://mobiledev.tw/intro-to-mafmicrosoft-agent-framework/)
- [MS Ignite 2026 Experience Share](https://mobiledev.tw/ms-ignite-2026-experience-share/)
- [MAF Agent Skill](https://mobiledev.tw/agent-skill-in-mafmicrosoft-agent-framework/)
- [DevUI for MAF](https://mobiledev.tw/devui-for-maf/)
- [MAF with Workflow](https://mobiledev.tw/maf-with-workflow/)
- [TheMealDB API](https://www.themealdb.com/api.php)
- [Agent Skills](https://learn.microsoft.com/en-us/agent-framework/agents/skills?pivots=programming-language-python)
