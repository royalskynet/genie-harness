# 計畫：讓「先查輪子、派工、問對問題」真的被照做

日期：2026-12-01　狀態：建議，尚未實作　追蹤：見連到本檔的 issue

## 問題

Genie 有三條行為規則，目前執行力不一樣：

| 規則 | 現在放在哪 | 執行力 |
|---|---|---|
| 動手前先查官方文件、社群經驗、現成輪子 | `router/wheel_gate.py`（hook）＋ AGENTS.md | 有閘，但只擋「新檔」與 `ExitPlanMode` |
| 機械活派給代理，工單要帶會失敗的驗收指令 | AGENTS.md「派代理」段（純文字） | 沒有閘 |
| 需求模糊時問對問題 | `ambiguous_request` 的 `DO:`、AGENTS.md | 只問目標；靠例句比對觸發 |

## 依據

每一條都附來源。標「只讀摘要」的沒有讀全文。

### 規則寫在哪一層，決定會不會被照做

1. **禁令寫在規則檔，會被照做。** 一份 48 次的實測：沒寫禁令時 10/10 次用了被禁的指令；寫了禁令 0/25 次，禁令埋在 128 行中段、放檔尾、旁邊有互相矛盾的指示都一樣。樣本小，作者自己說這是一致性論證，不是顯著性檢定。
   <https://github.com/yurukusa/cc-safe-setup/discussions/1091>
2. **「先做某個額外步驟」寫在規則檔，幾乎不會被照做。** 兩個對照實驗（9 runs、82 attempts）：完整規則檔 16.4/30，與沒給指引相同；動作當下的兩句提示 26.7–28.7/30。
   <https://james-coombs.com/blog/why-your-claude-md-rules-dont-work/>
3. **hook 擋得住動作，改不了意圖。** 同一份 48 次實測：hook 條件下模型 13/13 次仍然嘗試，全部被擋。所以 deny 訊息必須帶下一步，否則只是多一次失敗。
4. **官方立場一致。** 規則檔是指引，每一行互相搶注意力；硬規則放 PreToolUse hook。
   <https://academy.claude.com/courses/claude-code-in-action/a-claude-md-that-follows>、<https://code.claude.com/docs/en/hooks>
5. **指令數量本身已不是主因。** IFScale 2025 年量到 500 條時最佳模型 68%；2026 年重跑，前沿模型的掉落點約在 2000 條。Genie 的規則量遠低於此，所以問題在「層」不在「條數」。
   <https://arxiv.org/abs/2507.11538>（只讀摘要）、<https://arize.com/blog/llm-instruction-following-benchmark-2026/>
6. **量測要有觀察者。** 沒有 hook 在記錄時，「0 次違規」和「沒人在看」分不出來。同一份實測的第一輪就因為 n=1 差點發出錯結論。

### 派工為什麼特別難靠文字

7. Claude Code 的系統提示內建「使用者沒要求就不要呼叫 Agent 工具」。專案層的文字規則蓋不過它。官方支援的唯一提升方式，是在**具名代理**的 `description` 寫 PROACTIVELY／MUST BE USED，而且只對那一個代理有效。
   <https://github.com/anthropics/claude-code/issues/82456>、<https://github.com/anthropics/claude-code/issues/75214>（兩條都已關閉）

### 問對問題

8. 模型分不出規格清楚與不清楚；一旦互動，表現最多提升 74%。<https://arxiv.org/abs/2502.13069>（只讀摘要）
9. 把「偵測缺資訊」跟「執行」拆成兩個角色，解題率 69.4%，接近完整規格。<https://arxiv.org/abs/2603.26233>（只讀摘要）
10. 缺目標害完成率；缺限制害合規，而且澄清救不太回來。<https://arxiv.org/abs/2610.18090>（只讀摘要）
11. 限 1–3 題保住 86–94% 成效，使用者負擔少 36–73%。<https://arxiv.org/abs/2610.24411>（只讀摘要）
12. 問過澄清問題後，使用者更少檢查答案，錯的也照收（N=180）。<https://arxiv.org/abs/2611.01087>（只讀摘要）

### Genie 現況（讀原始碼確認）

- `wheel_gate.py` 只在「不存在的新檔」與 `ExitPlanMode` 擋；裝新依賴不擋。deny 不寫記錄檔。
- `wheel_gate.py` 檔頭記載一次量測：最近 400 輪有 358 輪是 `conf=low`，所以 `DO:` 大多數時候不會出現。
- `claude/hooks.json` 沒有任何掛在 Agent／Task 派工內容上的檢查。
- `ambiguous_request` 的 `DO:` 規定只問一題、最多三種讀法，這與第 11 點一致，不用改。

## 設計原則

從依據推出四條，後面每一項都照這四條：

- **P1 禁令留文字，流程上 hook。**「不要做 X」寫在 AGENTS.md 就夠；「做 Y 之前先做 Z」一律做成 hook 或 `DO:`。
- **P2 deny 訊息要帶下一步指令。** 一句說被擋的原因，一句給能直接照抄的指令。
- **P3 用證據解鎖，不用宣告解鎖。** 閘只在「查詢真的跑過」時打開，模型說「我查過了」不算。
- **P4 每個閘都留觀察記錄。** 沒有記錄就無法知道改動有沒有效。

## 第一段：根治

### A. 先查輪子

- **A1 `wheel_gate` 加擋「裝新依賴」。** `npm install <pkg>`、`pip install <pkg>`、`brew install`、`cargo add`、`go get` 帶套件名時算 gated。不帶套件名的（`npm install`、`pip install -r`）不算，那是還原既有依賴。
- **A2 改寫兩段 deny 訊息（P2）。** 現在的訊息說「先跑 wheel skill」。改成直接給登記簿查詢那一行指令，加一句查完重送同一個動作。
- **A3 `conf=low` 的 build／選型輪次補一句 `DO:`。** 只在訊息命中「做一個／寫一個／裝／選哪個」這類詞時補，不做模型呼叫。

### B. 派工

- **B1 附一個具名代理定義（P1 的例外：這是能力供給）。** `description` 寫明 PROACTIVELY 與適用範圍：批次改檔、搬運、格式轉換、照範本產檔。這是依據 7 裡官方唯一支援的做法。
- **B2 新增派工驗收閘。** PreToolUse 掛在 Agent／Task。prompt 裡找不到驗收指令就 deny，訊息附工單範本。判定用機械規則：有一段程式碼區塊，內容不是只有 `echo`／`true`。失敗時放行（fail open），與其他閘一致。
- **B3 AGENTS.md「派代理」段不加字。** 文字層已經到上限，加字無效（依據 2）。

### C. 問對問題

- **C1 `ambiguous_request` 的那一題優先問限制。** `DO:` 加一句：三種讀法都看得出目標時，改問不能碰什麼、能不能花錢、給誰看（依據 10）。
- **C2 問完之後的那一輪，回報尾端列假設。** 由 router 在 `continue` 輪次、且上一輪是 `ambiguous_request` 時補 `DO:`：「回報最後一行寫『我照這些假設做的：…』」（依據 12）。
- **C3 規格缺口的機械偵測。** build／execute 類訊息同時缺「對象」與「完成長什麼樣」時，視為 `ambiguous_request`。先只記錄不改路由，看一週命中再決定開不開。

不做的事：多輪追問式對話。超過三題後成效幾乎不再增加（依據 11），也和「不可逆四種以外不問」衝突。

## 第二段：預防加固

- **D1 每個閘寫一行 JSONL 記錄（P4）。** 欄位：時間、閘名、結果（`armed`／`deny`／`pass_after_lookup`／`opened_after_max`／`not_gated`）。不記訊息內容與路徑，只記類別。`decide_gate` 已經有 `~/.genie/decide.log`，沿用同一格式與同一個關閉開關。
- **D2 一支零 token 的統計腳本。** 讀 D1 的記錄，每個閘輸出一行：觸發數、擋下後照做的比例、靠上限放行的比例。不排程，手動跑或併進 `selftest.py`。
- **D3 測試。** 每個新判定至少一個會失敗的測試：A1 的套件名判定、B2 的驗收區塊判定、C3 的缺口判定。

## 驗收

- `python3 -m pytest router -q` 全過，且新增的測試在把判定邏輯改錯時會 fail。
- A1：`echo '<npm install left-pad 的 PreToolUse payload>' | python3 router/wheel_gate.py` 在未查詢的 session 回 `deny`；先跑過登記簿查詢後同一 payload 放行。
- B2：沒有驗收區塊的 Agent payload 回 `deny`；有的放行；餵壞掉的 JSON 時放行。
- D2：統計腳本對一份固定的樣本記錄檔輸出固定結果（golden file 比對）。
- 上線一週後跑 D2。判準：`opened_after_max`（擋兩次後放行）佔 deny 的比例低於三成。高於三成表示 deny 訊息沒有用，回頭改 A2。

## 順序與風險

1. D1 → D2（先有量測，否則後面無法判斷有沒有效）
2. A2 → A1 → B2
3. C1 → C2 → C3（C3 先只記錄）
4. B1、A3

| 風險 | 對策 |
|---|---|
| 閘變多，正常工作被擋 | 每個閘每個 session 最多擋兩次；全部 fail open；各有環境變數開關 |
| A1 誤判還原依賴為新依賴 | 只在指令帶明確套件名時擋 |
| C2 讓回報變長 | 只在上一輪真的問過問題時才要求 |
| B1 的 PROACTIVELY 讓代理被過度呼叫 | `description` 寫明適用範圍；D1 記錄呼叫數，一週後檢查 |

## 輪子卡

```
輪子：設定｜借鏡（沿用 Claude Code 原生 hook 與具名代理 description；借 ask-or-assume 的偵測與執行分離）
深度：Standard　降級：論文只讀摘要；本機 route.log 這輪沒量（被本機敏感資料閘擋下，數字引自 wheel_gate.py 檔頭）
術語：instruction adherence／point-of-action enforcement｜clarification-seeking、task underspecification｜需求工程稱 requirements elicitation
候選：原生 PreToolUse hook（官方）｜具名代理 PROACTIVELY（官方）｜淘汰：akai54/context7-enforcer ★0，採用量太低，只確認方向相同
官方：https://code.claude.com/docs/en/hooks
社群共識：硬規則上 hook、規則檔保持精簡；禁令類文字規則實測有效（cc-safe-setup #1091、james-coombs.com）
警示：澄清提問會降低使用者審查（arXiv 2611.01087）；兩份社群實測樣本都小
```
