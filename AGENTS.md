# 冰箱開飯專案

## 專案身分

- 專題中文名稱為「冰箱開飯」。
- GitHub 儲存庫名稱使用 `fridge-agent`。
- 已確認 GitHub 儲存庫為 `Srainasya/fridge-agent`，網址為 https://github.com/Srainasya/fridge-agent。
- 現有本機專案資料夾為 `fridge_agent`。在這個資料夾繼續開發。
- 使用者要求 GitHub Connector 僅選取本專題儲存庫。後續 GitHub 寫入以 `fridge-agent` 為目標，先核對遠端擁有者與網址。

## 共同開發

- 保留 `.env.example` 作為組員設定範本，個人設定檔與 SQLite 庫存依 `.gitignore` 管理。
- 原有庫存依各電腦保存。多人共享即時庫存需要共用後端。
- 共同操作與啟動步驟維護於 `README.md`。
- 核心驗證命令為 `python -m unittest discover -s tests -v`。
