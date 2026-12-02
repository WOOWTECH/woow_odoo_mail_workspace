# 驗證狀態

以下為 2026-10-12 的既有執行結果摘要，不代表 GitHub CI 已執行。

| 範圍 | 結果 |
| --- | --- |
| 後端模組測試（包含舊郵件 subtype 修正） | 兩個正式資料副本各 24 項通過；兩個 demo 各 24 項通過 |
| 最新 Odoo 紫色／表格版，隔離瀏覽器操作 | 24 項通過，JavaScript 錯誤 0 |
| 最新外觀，四個部署環境的實際 HTTPS 頁面 | 各 12 項通過，合計 48 項，JavaScript 錯誤 0 |
| 版面退化驗證 | 重現修正前的 `o_action` class 後，同一可見性斷言失敗；修正版通過 |
| 郵件寄收（先前受控驗收） | demo 經實際郵件服務共 4 封寄收／回覆，附件雜湊一致，未重複匯入 |
| 使用者實際寄信 | 收件者確認信件进入 Gmail 一般收件匣；僅證明該次投遞 |

外觀驗證未在正式環境寄測試信、未變更郵件伺服器設定或重啟正式服務。
後端測試版本與部署版本必須分開確認：四個外觀部署中仍有一個環境保留舊後端，待維護時段升級；repo 包含已修正的後端來源。

## 重跑套件測試

只能在隔離資料庫執行，停用真實收寄信設定並限制網路：

```sh
odoo -d <isolated_db> -i woow_mail_workspace --test-enable \
  --test-tags /woow_mail_workspace --stop-after-init --no-http --max-cron-threads=0
```

更新已安裝的隔離模組時改用 `-u`。套件測試使用合成資料，測試寄信的路徑將實際 SMTP 呼叫替換為禁止呼叫的 mock。

## 尚未宣稱完成

完整個人信箱綁定、IMAP 雙向同步、CC/BCC、完整投遞狀態 UI，以及全面的大附件／併發／長期運行驗收。

## 2026-11-26 整合版驗證

- 原生 Odoo 18 隔離資料庫：兩個模組合計 63 項測試，0 失敗、0 錯誤。
- 新增 5 項整合測試：管理員視圖、一般使用者拒絕存取、單一應用入口、結果不確定禁止重試、設定頁與確認對話。
- 將相同 5 項斷言套到修正前程式：1 項失敗、3 項錯誤；確認能識別整合尚未完成。
- 升級演練保留既有失敗帳本、原始郵件附件與錯誤原因。
- 現有正式映像中的草稿來源驗證、錯誤遮蔽與重試路由修正已保留。
- 測試網路全面禁止出入站，沒有複製正式帳密、沒有重試正式失敗郵件。
- 此版尚未部署正式平台；正式環境為單副本 Recreate，需安排維護重載。

- 使用與目前正式平台相同 digest 的映像，隔離資料庫再跑 63 項，0 失敗／0 錯誤。
- TLS/CA 離線 5 項通過；兩個隔離環境各 18 項瀏覽器檢查通過（原生異常清單、同頁表單、確認取消、手機、設定、密碼遮蔽與權限）。
- 平台 Python logging 對字串 INFO 的映射為 25，原測試因此漏接 Logger.info 的 20 級訊息；已改用 logging.INFO 數值，保留錯誤內容必須遮蔽的全部斷言。


## 2026-12-02 寄件狀態與個人信箱（開發分支，未正式部署）

- Odoo 18 隔離資料庫：99 項後端測試，0 失敗、0 錯誤；涵蓋 workspace、durable 與 personal。
- 實際 imaplib/smtplib 對本機回環 TLS 測試伺服器：13 項通過。驗證收寄、附件、旗標、UID MOVE、Sent APPEND、排程不重送、當機結果不確定、不信任憑證及主機名稱不符拒絕。未對外投遞。
- Playwright 原生 Odoo GUI：21 項通過，JavaScript 錯誤 0，追蹤像素請求 0；含原生密碼表單實際保存、手機及附件／RPC 隔離。
- 反向驗證：原 workspace 1.1.0 對新增 5 項狀態測試有 4 個缺欄位錯誤；去掉 UIDVALIDITY 保護後，同一安全斷言失敗。恢復保護後全套通過。
- 實測修正：停用的 fetchmail 也須阻擋登記個人信箱；中斷 FETCH 不得推進游標；原生唯讀信箱欄位需隨設定精靈送回；密碼輸入僅保存密文，包含 transient 表。
- 隔離 pod 為 deny-all、無 service token／正式 Secrets／正式 PVC、cron workers=0；只有手動測試的合成寄件工作呼叫本機回環 SMTP。
- 尚未完成：指定服務商實測、正式部署、OAuth、長期容量／負載驗收。這不是完整商業放行證明。

## Personal mailbox live-service acceptance (2026-12-02)

Dedicated QA connected to actual mailcow over verified IMAP TLS and SMTP STARTTLS.
Native password setup, real delivery to the QA mailbox, attachment hashes, unread
preservation, read/unread synchronization, folder creation and UID MOVE, Sent
uniqueness, and unrelated-administrator access denials were exercised.
These are actual server checks, not claims of external Internet inbox placement.

Two issues found with Dovecot were fixed:
- INBOX now participates in every bounded batch; the remaining folders rotate
  fairly. The real six-folder ordering previously delayed INBOX by another cycle.
- UID MOVE checks authenticated CAPABILITY, because imaplib's cached pre-login
  capabilities omit MOVE on Dovecot.

The final backend suite passes 101 tests with zero failures/errors. Each added
regression fails against its previous implementation. No customer deployment,
OAuth acceptance, external-provider round trip, or commercial capacity signoff
is implied by these results. Raw operational evidence and credentials are kept
outside this public repository.

## Google Workspace live acceptance (2026-12-02)

A user-authorized existing mailbox was bound to dedicated QA through the native
masked credential wizard, using an application password and verified IMAP TLS
993 / SMTP STARTTLS 587. No Cloudflare routing or customer deployment changed.
Two actual self-addressed messages (including a native reply) traversed Google
SMTP and IMAP. Independent IMAP and Gmail web search confirmed the messages;
attachments, thread headers, a single provider-owned Sent copy, read/unread
round trips, native search, label creation, UID MOVE, and unrelated-admin denials
passed. The GUI/protocol checks total 31; browser JavaScript errors were zero.

The real large mailbox exposed a flag-polling delay: remote historical UIDs with
no indexed local message unnecessarily occupied the rotation. Polling now
rotates through locally indexed, still-present UIDs; new messages retain their
normal metadata fetch. The regression failed against the old implementation,
and all 102 backend tests pass after the fix.

QA-only initial UID watermarks skipped historical import; that is test setup,
not a new user-facing synchronization-date feature. Background synchronization
was paused after acceptance. One transient sync failure recovered on the next
normal scheduled run; the send jobs were never retried. This does not establish
a delivery SLA, a cross-provider round trip, OAuth support, or commercial
capacity signoff. Raw mailbox data and credentials are excluded from this repo.
