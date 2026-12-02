# WooW 個人信箱（Odoo 18）

此延伸套件把獨立 IMAP/SMTP 個人信箱接到既有「郵件」應用。使用 Odoo 原生清單、搜尋、資料夾篩選、表單、附件與撰寫頁；外部郵件本文使用隔離 iframe。業務郵件工作區及 durable fetchmail 保持原有用途。

## 目前功能

- 個人信箱收信、搜尋主旨／寄件者／收件者／已同步內文、附件下載。
- 同步遠端資料夾、建立資料夾、移動郵件（包含移到垃圾桶）。
- 已讀／未讀雙向同步；開啟閱讀頁不會自行改變遠端旗標，請用明確按鈕操作。
- 原生草稿、新信、回覆、轉寄；轉寄複製附件，不移動原附件。
- 私人寄件佇列、SMTP 接受／部分拒收／失敗／結果不確定及寄件備份狀態。
- SMTP 接受後 APPEND 到選定的 Sent；本來會自行儲存寄件備份的服務商由管理員勾選，避免重複副本。
- 一個郵件應用中的獨立入口：個人信箱、個人草稿與寄件狀態、我的信箱連線。

## 設定流程

1. 部署管理員安裝 `woow_mail_workspace` 18.0.1.2.0 與此 addon（相依 durable 保留）。
2. 部署端提供 `WOOW_MAIL_KEY_FILE`，指向 Fernet 金鑰檔案。檔案需讓 Odoo 程序可讀且權限 0600/0400；所有 web/cron 副本使用同一把金鑰。沒有金鑰時，儲存帳密會明確拒絕，沒有預設金鑰。
3. 在 Odoo「郵件 → 個人信箱伺服器」由設定管理員新增核准端點：IMAP TLS 993；SMTP STARTTLS 587 或 TLS 465。這些欄位不能填 URL。
4. 本人到「我的信箱連線」新增信箱，填完整 email，設定 IMAP 與 SMTP 密碼／服務商應用程式密碼，測試 IMAP，立即同步。
5. 指定寄件備份資料夾，確認後啟用同步。同步 cron 每兩分鐘；寄件 cron 每分鐘。測試 IMAP 不會寄信。
6. 若服務商要求 OAuth，本版尚未實作 OAuth，不能用登入成功的假設取代實測。

金鑰應由部署流程透過 Secret 檔案掛載，不進 Git、不存資料庫、不印到日誌。DB 備份與金鑰分開保管；還原需要兩者。未實作自動輪替，輪替前需要既有密文重加密流程，不能直接換掉金鑰。

## 隔離與故障行為

- 個人帳號／資料夾／郵件／草稿均有全域本人與公司 record rule；一般 Odoo 設定管理員不會因此取得他人的個人信箱內容。具資料庫或主機控制權的操作者仍屬信任邊界。
- 寄件與收信憑證加密存放在無使用者 ACL 的獨立模型；一般 ORM/RPC 不回傳密文或明文。密碼輸入欄位不入資料表；transient wizard 也只保存加密輸入，成功儲存後移除。取消或未完成的加密輸入依 Odoo transient 清理機制處理。
- 伺服器端點只有管理員能建立。已有帳號的端點不可改指向新主機；信箱本人也不可改帳號身分或所有人。
- `ingest`、`bridge`、`submit` 及現有 fetchmail 使用中的帳號（含停用紀錄）拒絕作為個人信箱。
- 私人郵件不進 `mail.message`／業務通知、不通知追蹤者。附件依私人記錄權限存取。
- 只用 UID+UIDVALIDITY 定位。信箱重建保留舊本機副本並重新同步，舊 UID 不得直接操作遠端。
- 收信使用 BODY.PEEK，不會把所有信標成已讀。移動只接受 UID MOVE，不退回 COPY/DELETE/全信箱 EXPUNGE。
- 遠端已刪除或移走的信保留本機副本，預設搜尋隱藏；沒有永久刪信按鈕。
- 送出先提交 `sending` 狀態，再呼叫 SMTP。連線在 DATA 階段中斷，或程序在交接後當機，都保留「不確定」，不自動重寄。
- SMTP 結果先提交，再儲存寄件副本。APPEND 失敗不會重寄 SMTP；不確定的備份需要人工核對。
- 伺服器原始錯誤不顯示於狀態或日誌，避免夾帶憑證、收件者及本文。

## 同步範圍與限制

- 僅標準 IMAP/SMTP 密碼登入；未做 Gmail/Microsoft OAuth、Gmail 專屬標籤語意或 IMAP IDLE。
- 每次最多同步四個資料夾：收件匣每輪優先，其餘資料夾輪流處理；每資料夾最多 50 封新信及 200 封已匯入郵件的旗標；不會輪詢尚未匯入的歷史郵件旗標而延遲目前郵件。首次大信箱需多輪；搜尋只涵蓋已同步內容。
- 每資料夾最多 100,000 個 UID，最多 200 個資料夾；超限停止該批並顯示同步失敗。
- 單封上限 20 MiB（包含 MIME 編碼）。過大的來信留下提示列，不下載本文／附件；寄件超限會拒絕排隊。
- 本機草稿不會同步到外部 Drafts。資料夾改名／刪除請在原信箱操作，下次同步會偵測；本版不提供遠端資料夾刪除。
- 不做外部退信解析或已讀回條追蹤；SMTP 接受不是送達或已讀。外部來信中的退信仍會以一般郵件同步。
- 專用 QA 已完成真實 mailcow 與 Google Workspace 應用程式密碼驗收；Google 測試為同帳號自寄與回覆，並非不同服務商間的往返驗收。正式部署、容量評估與長期測試仍未完成。

## 開發驗證與回退

只在隔離 DB 執行，禁止對正式 DB 執行此示例：

```sh
odoo -c <isolated.conf> -d <isolated_db> \
  -i woow_mail_personal --test-enable \
  --test-tags /woow_mail_workspace,/mail_fetchmail_durable,/woow_mail_personal \
  --stop-after-init --no-http --max-cron-threads=0
```

測試使用 `.invalid` 地址與 fake transports；另有本機回環 TLS IMAP/SMTP 整合驗證，不對外投遞。
正式部署前需 DB/filestore/程式及金鑰的匹配備份、先隔離升級演練，再排維護。停用個人帳號會停止排程同步及尚未開始的寄件；不要用卸載刪掉私人資料／寄件證據來回退。

規格依據：
- [IMAP RFC 9051](https://www.rfc-editor.org/rfc/rfc9051.html)：UID 身分、BODY.PEEK、旗標與 MOVE。
- [Odoo 18 安全模型](https://www.odoo.com/documentation/18.0/developer/reference/backend/security.html)：ACL、全域 record rule 與 RPC 邊界。
