# Changelog

每一版改了什麼。最新的在最上面。 · What changed in each version, newest first.

## Unreleased

- 安全閘可讀本機例外清單 `~/.genie/guard-allow.json`：只影響管理者權限規則，只限 Bash 工具，整條指令逐字相等才放行；沒有萬用字元，也不附預設例外。檔案缺失、格式錯誤、不屬於目前使用者，或群組／其他人可寫時，一律當空清單照擋；Windows 無法確認擁有者，清單不生效。安全閘也會擋 agent 對這份清單的常見寫入方式。 · The safety gate can read a local list, `~/.genie/guard-allow.json`. It affects only the administrator rule, only the Bash tool, and only a whole command that matches literally; there are no wildcards and no default entries. A missing, malformed, foreign-owned or group/other-writable file counts as empty, and so does any file on Windows, where ownership cannot be checked. Common ways for an agent to write the list are denied.
- 新增 `WHEEL (auto, …)`：訊息屬於修復、決定、設計優化、調研四種場景時，自動要求跑 wheel，不必手動輸入 `/wheel`；這幾種場景一律要查社群並附連結，或寫明哪些來源沒回應。純機械指令（合併、提交、刪除、改名）與「修好了嗎」不觸發。觸發詞在 `route_data.json` 的 `wheel_auto`，以 98 則手動 `/wheel` 與 618 則一般訊息校準：命中 84%，一般訊息觸發 11%（同一批樣本，非獨立驗證）。 · New `WHEEL (auto, …)` line: fix, decide, design and research messages now ask for wheel without a typed `/wheel`, and the community check is required for them. Mechanical orders do not trigger it.
- 新增 `BRIEF:`：訊息太短或太鬆時，模型先把它翻成一份完整提示詞（素材、成品與數量、給誰、上限、不准動的部分、怎麼驗收）再動手，並附 14 種句型讓模型挑；使用者給的名稱、數字、長度與格式一律照舊；說「寫成提示詞」就直接給可貼上的完整版。不多呼叫模型；一個 session 給一次，壓縮後再給一次；「好」、危險動作、完整工單不附。句型整理自 Google「70 of our most helpful tips and prompts of 2026」，注入方式參考 severity1/claude-code-prompt-improver。 · New `BRIEF:` note: for a short or loose message the model first turns it into a complete prompt (material, deliverable and count, audience, limits, what stays unchanged, how to check), choosing from 14 shapes; names, numbers, lengths and formats the user gave stay fixed; asking for the prompt itself returns it ready to paste. No extra model call; given once per session and again after a compact; never with go-aheads, risky actions or full work orders. Shapes distilled from Google's "70 of our most helpful tips and prompts of 2026"; injection style follows severity1/claude-code-prompt-improver.
- 流程閘（輪子、派工、決定、完成、歸因、claim）改成只提醒、不擋：工具照常執行，回覆照常收尾，同一則提醒一個 session 不重複。安全閘 `guard_dangerous` 不變。`gates.jsonl` 判定照舊記錄，多一欄 `mode: remind`。`GENIE_DONE_GATE=block` 仍可讓完成、歸因、claim 閘恢復攔截。 · Process gates (wheel, delegate, decide, done, blame, claim) now remind instead of blocking: the tool still runs, the turn still ends, and a reminder is not repeated. The safety gate `guard_dangerous` is unchanged. `gates.jsonl` keeps the same verdicts plus `mode: remind`. `GENIE_DONE_GATE=block` still restores blocking for the done, blame and claim gates.
- 修正兩個閘門的誤擋，真正攔截不變：安全閘不再把 grep/rg 的引號內搜尋樣式、zsh glob 的 `(js|sh)` 分枝、只會寫進檔案的 heredoc 內文當成危險指令或外層 `cat` 的參數；JS/TS 檔內的 regex alternation 不再當 SQL。資料庫客戶端在場的搜尋輸出、餵給 shell／直譯器或可執行檔的 heredoc、未遮值的環境變數與憑證讀出照擋。輪子閘不再把 `find -exec` 當 Python `exec`、不再把純資料 heredoc（只限 cat／tee 寫入）內文的另一個 heredoc 當新檔，並能展開同一指令裡安全的字面值路徑變數；裝了 o skill 時，o 工單直接下層的檔案不擋。第一個非文件新檔、會被 shell 執行的巢狀寫檔、含糊或來自命令代換的變數、會寫出或被複製的暫存腳本照擋。 · Fixed false positives in both gates without loosening real interception: the guard no longer treats quoted grep/rg patterns, zsh glob alternation such as `(js|sh)`, heredoc text that only becomes file content as dangerous commands or as arguments of the outer `cat`; regex alternation in JS/TS files is no longer read as SQL. Search output when a database client is present, heredocs fed to shells/interpreters or executable files, unmasked environment values, and credential readouts remain blocked. The wheel gate no longer treats `find -exec` as Python `exec` or a nested heredoc inside pure data written only by cat/tee as a new file, and it expands safe literal path variables from the same command; files directly inside an o ticket are exempt while the o skill is installed. The first new non-document file, nested writes executed by a shell, ambiguous or command-substituted variables, and scratch scripts that write, are copied out, or remain unrun remain blocked.
- 可以在 Windows（Git Bash）上跑：0.7.x 的每個 hook 一啟動就因為 `import fcntl` 當掉、靜默放行，現在改用 `msvcrt` 上鎖；hook 輸出固定 UTF-8；安全閘、輪子閘、宣稱檢查認得 `C:\...` 與 `C:/...` 路徑；`install.sh` 在 Windows 建真正的連結（不行就用 junction），Codex hook 指令與信任鍵改成 Codex 在 Windows 用的格式；`python3` 不存在時改用 `python`。CI 加跑 Windows。 · Runs on Windows (Git Bash): in 0.7.x every hook died on `import fcntl` and silently failed open; locking now goes through `msvcrt` there. Hook output is always UTF-8; the guard, wheel gate and claim check recognise `C:\...` and `C:/...` paths; `install.sh` creates real links on Windows (a junction when symlinks are refused) and writes Codex hook commands and trust keys in the form Codex uses there; `python` is used when `python3` is missing. CI now also runs on Windows.
- 每則訊息附加的提示變短：同一段固定指示一個 session 只給一次完整版，壓縮對話後再給一次；低信心不附 `DO:`；代理信件與 Orca 通知不給建議（金鑰警告照給）。危險動作的停下確認與所有閘門不變。 · Per-message notes are shorter: each fixed instruction is given in full once per session and once more after a compact; low confidence carries no `DO:`; agent mail and Orca notices get no advice (the secret warning stays). The stop-and-confirm order for risky actions and every gate are unchanged.
- 停損新增第三軸「派工軸」：每張單最多重工 2 次、退件理由轉成機械驗收、審查一次列完、驗收須能失敗、基礎設施 bug 擋到第 2 張單才修、工具失敗先查派工設定、失敗分層回報。 · Stop-loss gains a third axis, dispatch: at most 2 reworks per ticket, rejection reasons become mechanical acceptance checks, reviewers list every issue once, acceptance must be able to fail, an infra bug waits for a second ticket, tool failures are triaged against dispatch settings first, and failures are reported by layer.

## 0.7.3 — 2026-12-20

- 移除 Genie-advisor（`!advisor`、`prefs.py advisor`）：Claude Code 的 advisor 工具已宣布廢棄。 · Removed Genie-advisor (`!advisor`, `prefs.py advisor`) — Claude Code's advisor tool is deprecated.

## 0.7.2 — 2026-12-20

- 測試、安裝自檢與 session 啟動自檢不再寫入使用者真正的 `~/.genie`（diagnostics、route.log、gates.jsonl、prefs.json）；先前 diagnostics 的例外次數與 route.log 裡的假金鑰大多來自測試。 · Tests, installer self-checks, and the session-start self-check no longer write to the user's real `~/.genie` (diagnostics, route.log, gates.jsonl, prefs.json); most earlier diagnostics counts and the fake keys in route.log came from the test suite.

## 0.7.1 — 2026-12-20

- route.log 的遮蔽補上所有已知金鑰形狀：AWS `AKIA…`、PEM 私鑰整塊，以及原本偵測得到卻沒遮的其他形狀；改成先遮蔽全文再截 200 字，跨過截斷點的金鑰不再漏出片段。 · route.log redaction now covers every known key shape (AWS `AKIA…`, whole PEM private-key blocks, and the other shapes the hook already detected but did not mask), and redacts the full prompt before the 200-character cut so a key straddling the cut no longer leaks a fragment.

## 0.7.0 — 2026-12-19

- 注入改為按需：AGENTS.md 開場從 3422 降到 1663 字元；router 只在可行動的意圖給一行 `DO:`，eval_set 每輪平均注入從 1816 降到 154 字元；預設 prefs 平常靜默，說看不懂或人話時才注入等級口吻；wheel 沒安裝時 router 與 wheel_gate 完全靜默。 · Conditional injection: AGENTS.md session-start text drops from 3422 to 1663 characters; the router emits one `DO:` line only for actionable intents, cutting eval-set per-turn injection from 1816 to 154 characters on average; default prefs are normally silent, while confusion/plain-language prompts load the level register; with wheel absent, both the router and wheel gate stay silent.
- 四個 Claude Code Stop hook 合成 `stop_gate.py` 單一程序派發，規則與判定不變。 · The four Claude Code Stop hooks now share one `stop_gate.py` process, with unchanged rules and decisions.
- 災難指令、路由 dispatch、prefs 的靜態表改成 JSON 資料；刪除沒有入口的 transcript_usage、gate_stats 與 claim_check CLI；vendored ether-code 只留 SKILL.md、references 與授權。 · Static guard, router-dispatch, and prefs tables moved to JSON; unreachable transcript_usage, gate_stats, and the claim_check CLI were removed; vendored ether-code keeps only SKILL.md, references, and its license.
- `genie-code` 接住 AGENTS.md 壓縮後搬出的九條實作底線；plugin 版本升到 0.7.0，讓 Claude Code 的更新流程看得見這次 release。 · `genie-code` now carries the nine implementation rules moved out of the compressed AGENTS.md; the plugin version is 0.7.0 so Claude Code update flow can see this release.

## 0.6.0 — 2026-12-09

- 新增 Genie-advisor（預設關閉）：借鏡 Claude Code 的 advisor，並照其社群抱怨修正三點——不重送整份對話（問題上限 4 KiB、回答 2 KiB）、花費可見（每筆諮詢一行 metadata 到 `~/.genie/advisor.jsonl`，`python3 router/prefs.py advisor usage` 查當日）、防迴圈（全機每日 3 次兩家宿主共用、顧問子程序不能再諮詢）。`!advisor on` 開啟（自動選另一家 CLI），`!advisor codex|claude` 指定，`!advisor off` 關閉。開啟後每個 session 注入一次操作說明；連敗閘與輪子閘介入時附上調用方式，模型自己決定要不要問。Windows 上兩家 CLI 的 npm `.CMD` shim 需要完整路徑才能起子程序；stdin 一律 UTF-8 bytes，cp950 環境不再被 codex 拒收。 · New Genie-advisor (off by default), borrowing Claude Code's advisor pattern with three fixes informed by its community complaints: no full-transcript re-reads (prompts capped at 4 KiB, answers at 2 KiB), visible spend (one metadata line per consult in `~/.genie/advisor.jsonl`, `python3 router/prefs.py advisor usage`), and loop guards (3 consults per machine per day across both hosts, the adviser's own child cannot consult). `!advisor on` enables with the other host's CLI, `!advisor codex|claude` picks one, `!advisor off` stops everything. Enabled sessions get the how-to line once; the fail-streak and wheel gates surface it again exactly when a second opinion pays. On Windows both CLIs are npm `.CMD` shims that need full paths to spawn; stdin is always UTF-8 bytes so cp950 locales no longer get prompts rejected.
- AGENTS.md：經 suoha_ai 整理的 poteto（lauren）做法，只收新增的一條——同一個糾正出現第二次，寫成 hook／測試／lint，不再加規則文字。其餘幾點（復述、實證、修根因）已被 prefs、claim_gate、genie-fix 涵蓋，不重複。 · AGENTS.md: from suoha_ai's write-up of poteto's habits, keeps the one new rule: a correction that repeats becomes a hook/test/lint, not another line of rules. The rest (restate, be empirical, fix root causes) is already covered by prefs, claim_gate and genie-fix.

## 0.5.9 — 2026-11-11

- 常駐載入瘦身：prefs 砍掉和 AGENTS.md 重複的三句（停手規則、research 提示、「使用者不會打指令」），開場那份從 1562 降到 1166 bytes；Claude Code 上單則訊息只動一個開關時不再重送整段常駐規則；定期重送從每 12 則改成每 24 則（`GENIE_PREFS_REFRESH=<N>` 照舊可調）。停手規則現在只在 AGENTS.md，原句獨有的兩個子句（猜錯要整個重來也先問、問題一次問完）一併搬過去。 · Slimmer standing context: prefs drops three lines AGENTS.md already says (the stop rule, the research hint, "they cannot type commands"), 1562 -> 1166 bytes at session start; on Claude Code a message that flips one block no longer re-sends the whole always-on line; the periodic refresh goes from every 12th to every 24th prompt (`GENIE_PREFS_REFRESH=<N>` still tunes it). The stop rule now lives only in AGENTS.md, with its two extra clauses moved there (#52, #53).
- AGENTS.md：描述模糊時，動手前模型先自問三件事（專業詞、理論或研究、別的領域怎麼解），答案留在上下文當依據，不拿去問使用者。 · AGENTS.md: on a vague ask the model first asks itself three things (the term of art, the supporting theory or research, how other fields solve it) and keeps the answers in context; it does not ask the user (#51).
- 輪子閘：Codex 也註冊；抓 `apply_patch` 新增檔與 heredoc 寫檔；整個 session 沒查過現成做法時擋第一個新檔（`GENIE_WHEEL_FIRST=0` 關閉）；heredoc 內文不再誤判成寫檔；research 交給 `wheel` 時認得是 Genie 的 wheel。 · Wheel gate: registered for Codex too; catches `apply_patch` new files and heredoc writes; blocks the first new file in a session that never looked up prior art (`GENIE_WHEEL_FIRST=0` = off); heredoc bodies are no longer read as writes; research handed to `wheel` is recognised as Genie's wheel (#45, #46).
- 工單內的高風險動作：訊息本身已下令的照做，只在它沒講到的地方停；單行指令照舊等一聲好。 · A risky action inside a work order is carried out as ordered, stopping only on what the order does not cover; one-line risky orders still wait for a yes (#45).
- overlap：`/wheel` 指令殼取代已連結的 wheel skill 時提醒。 · overlap flags a `/wheel` command shim standing in for the linked wheel skill (#47).
- 災難指令閘：引號內的 `#` 不當註解，引號內的 `|;&<>` 當文字。 · Guard: `#` inside quotes is not a comment, and quoted `|;&<>` is text (#48).
- fail_streak：wheel 發動過的 session 連續失敗兩次時呼叫 wheel-it 的 `force trip`。 · fail_streak calls wheel-it's `force trip` after two failures in a session where wheel ran (#50).

## 0.5.8 — 2026-11-06

- numpy 改為選配：Codex 安裝沒有 numpy 時不再中止，只提醒；router 退回關鍵字比對，所有 hook 照常運作。 · numpy is now optional: the Codex installer warns instead of stopping, and the router falls back to keywords with every hook working.
- 災難指令閘：`gh release create` 改用自己的理由與解法（加 `--draft`），草稿版放行；heredoc 內文當資料，不再誤判成指令（餵給 shell 的 `bash <<EOF` 照查）。 · Guard: `gh release create` gets its own reason and a `--draft` remedy, and drafts pass; heredoc bodies are read as data unless fed to a shell (#40).
- 輪子閘：裝了 ds-claude 時，`task/verify.sh` 工單不擋，其他新檔照擋。 · Wheel gate skips `task/verify.sh` when ds-claude is installed (#41).
- 新增語氣抽查（`tone_gate.py`）與 genie-humanizer 中文翻譯腔規則：依同題配對研究，回覆有「不是 X 而是 Y」、結論冒號、頓號連排等 AI 腔，下一輪提醒，不擋回覆。 · New tone check (`tone_gate.py`) and Chinese translationese rules in genie-humanizer, from a paired human/AI study: AI-tone patterns in a reply produce a next-turn note, never a block.
- Claude Code 長對話回覆漂成英文：prefs 只在 SessionStart 送一次，系統提示與工具輸出都是英文，規則被沖淡。現在每 12 則訊息重送一次（`GENIE_PREFS_REFRESH=<N>`，`0` 關閉）；語言行明講工具呼叫之間的說明也照用；自我檢查發現釘了語言但 Claude Code 沒設 `language` 時提醒一次。 · Long Claude Code sessions drifted into English: prefs went out once at SessionStart and faded under English system prompt and tool output. They are now re-sent every 12th prompt (`GENIE_PREFS_REFRESH=<N>`, `0` = off); the language line covers notes between tool calls; the self-check flags a pinned language missing from Claude Code's `language` setting.

## 0.5.7 — 2026-10-31

- 長 session 換新對話提醒改為預設關閉：原本 150 分鐘後每 30 分提醒 /clear，前提「長 session 會崩」來自已修好的 client 記憶體洩漏。要提醒設 `GENIE_LONG_SESSION_MIN=<分鐘>`。 · The long-session /clear reminder is now off by default; its "long sessions crash" premise came from a since-fixed client memory leak. Set `GENIE_LONG_SESSION_MIN=<minutes>` to opt in (#36).

## 0.5.6 — 2026-10-28

- Windows 上 hook 讀 stdin 不再被系統 ANSI code page（如 cp950）亂碼：繁中提示詞先前會被誤判成 unsure，現在一律以 UTF-8 解碼。 · Hooks now decode stdin as UTF-8 on every platform, fixing CJK prompts being mojibake-misrouted to unsure under non-UTF-8 locales like Windows cp950 (#30).
- 五個 `genie-*` skill 瘦身。 · Slimmed the five `genie-*` skills (#34).

## 0.5.5 — 2026-10-25

- 開場注入瘦身：`AGENTS.md` 從 11.1KB 減到 3.3KB（Claude Code 開場約 4.0k → 1.5k token）。意圖表（`DO:` 已帶做法）、等級段（`register:` 已帶）、「不可關掉」段（hook 強制）、「說話」段（prefs 已帶）刪除；區塊說明改由 prefs 只送沒關掉的區塊；撞功能做法併進 `OVERLAP` 行本身。 · Slimmer startup injection: `AGENTS.md` 11.1KB -> 3.3KB (~4.0k -> 1.5k tokens on Claude Code). Content already carried by `DO:`, `register:`, hooks or prefs is gone; block hints are sent only for blocks that are not off; overlap guidance rides on the `OVERLAP` line (#32).
- 新增 `genie-fix` skill：修 bug 的流程（重現、根因、同型掃描、帶回歸檢查的修法、突變驗收）。 · New `genie-fix` skill: reproduce, root cause, same-pattern sweep, fix with a regression check, mutation-verified acceptance (#31).

## 0.5.4 — 2026-10-23

- 收尾閘（Stop gate）的提醒改到下一輪才注入，不再擋住回覆。 · Stop-gate notes are deferred to the next turn instead of blocking the reply (#27).
- 只改 `.json`／`.jsonl`／`.yml`／`.yaml`／`.csv` 這類資料檔，不再被判「改了檔卻沒跑」。 · Editing only data files (`.json`, `.jsonl`, `.yml`, `.yaml`, `.csv`) no longer triggers "changed files but ran nothing" (#28).
- `get.sh` 分兩種用法：
  - **一般**（`| bash`）：Genie 沒裝就裝、有新版就更新、最新就跳過；附加元件（wheel、fixindex、ponytail）沒裝的一個一個問，已裝的不動。
  - **完整安裝**（`| bash -s -- --all`）：沒裝的全部裝、不問；已裝的有新版先問要不要更新，最新就跳過。
  - `-y` 全部回答「要」。沒有終端機時，一般模式不裝附加元件，完整安裝一律回答「要」。
  `get.sh` has two modes: default asks about each missing add-on and leaves installed ones alone; `--all` installs every missing one, asks before updating installed ones, and skips what is latest. `-y` answers yes to everything.
- 已裝的判斷：plugin 比對市集版本號，git 安裝比對上游 commit。你自己的 wheel skill 或指令算已裝，不覆蓋。
  Installed vs. latest: plugins by marketplace version, git installs by upstream commits. Your own wheel skill or command counts as installed.

## 0.5.3 — 2026-10-20

- 一行安裝：`curl -fsSL https://raw.githubusercontent.com/royalskynet/genie-harness/main/get.sh | bash`。它會偵測電腦上的 `claude` 和 `codex`，沒裝的就裝，裝過的就更新。
  One-line install: `get.sh` detects `claude` and `codex`, installs what is missing and updates what is there.
- 新增這份 CHANGELOG。 · This changelog.

## 0.5.2 — 2026-10-20

- 更新 Claude Code 版改走 `router/safe_update.py`。原生的 `claude plugin update` 會刪掉舊版，開著的 session 的 hook 會找不到檔、擋下每個工具。新做法先備份，所有 scope 一起升，舊版留給還開著的 session，沒人用了才清掉。
  Claude Code updates go through `safe_update.py`: every scope at once, and the old version stays for sessions still running it.

## 0.5.1 — 2026-10-20

- 決定閘擋下時，訊息開頭加上 `Genie decide_gate:`，每擋一次也記一行到 `~/.genie/decide.log`。跟別的工具疊著跑時，看得出是誰擋的。
  The decide gate tags its deny message and logs each deny, so stacked tools can be told apart.

## 0.5.0 — 2026-10-20

防幻覺閘。 · Anti-hallucination gates.

- **完成閘**多查一件事：收尾引用了 commit 或 issue 編號，但這個 session 裡從沒出現過，就擋一次。
  Done gate: a cited commit or issue id never seen in the session blocks once.
- **決定閘**（新）：可逆的問題，模型自己已經標了唯一一個「(Recommended)」，就不准問你，直接照做。不可逆的問題一定要問，而且要附建議和理由。
  Decide gate (new): reversible question with one recommended option → do it; irreversible → must ask with a recommendation and reason.
- **歸因閘**（新）：收尾把失敗推給「模型太弱」或「timeout」，卻沒列任何替代原因，就擋一次。
  Blame gate (new): blaming the model or a timeout with no alternative cause blocks once.
- 同類指令連敗兩次時，提示要先寫反事實（換掉模型或拉長 timeout 也一樣失敗的話，原因是什麼）。
  Two failures in a row now ask for a counterfactual before a third try.
- 找輪子改成強制：該先查現成方案的那一輪，第一個新檔和計畫定案會被擋，查過才放行。
  Prior-art check is enforced by a PreToolUse gate, not only suggested.
- `wheel` 移出本 repo，改用 [royalskynet/wheel-it](https://github.com/royalskynet/wheel-it)。
  `wheel` moved out to its own repo.
- 等級與講人話重整：humanize 每一級預設開；beginner 第一次出現的詞都加括號註解；比喻最多 3 句。
  Levels reworked: humanize on at every level, beginner glosses each new term, at most 3 sentences of analogy.
- 說「更新 Genie／精靈」會路由到更新，並給這台主機真正能跑的指令。
  "Update Genie" routes to the host's real update command.
- CI：shell 語法、router／install／opencode 測試、gitleaks。
  CI runs shell syntax, router/install/opencode tests and gitleaks.

## 0.4.9 — 2026-10-14

- wheel 社群軸加計票（借鏡 Straitly-ai/consensus），用途不同的意見分開算，不硬湊票數。
  wheel tallies community votes, split by use case.

## 0.4.8 — 2026-10-13

- AGENTS.md 新增常駐的「寫程式時」段：先讀再寫、極簡階梯、測試要會失敗。
  AGENTS.md gains an always-on "when writing code" section.
- Codex 的 AGENTS.md 區塊改成覆寫更新，舊安裝也拿得到新規則。
  The Codex AGENTS.md block is upserted, so updates reach existing installs.

## 0.4.7 — 2026-10-13

- wheel registry CLI（find／add／check），取代手打 grep 和 printf。0.5.0 已隨 wheel 移出。
  wheel registry CLI; moved out with wheel in 0.5.0.
- 同類指令連敗兩次就提示停損。 · Two failures of the same command in a row inject a stop-loss hint.
- 災難指令閘多擋兩種：沒帶 label 的 `launchctl bootout`、把憑證值讀到畫面上。例外改成逐條白名單 `GENIE_GUARD_ALLOW`。
  Guard blocks label-less `launchctl bootout` and printing credential values; exceptions are a per-rule allowlist.
- SessionStart 自檢 guard、router、hook 路徑，健康時不輸出。 · SessionStart self-check, silent when healthy.
- `route_ext` 擴充點：使用者自己的路由表。 · `route_ext`: user routing table.
- 反假平衡：先講結論和信心，另一個可能要有證據才提。 · Verdicts first, with confidence; alternatives need evidence.
- opencode：`genie-dedup` 零 token 去重 plugin。 · opencode: zero-token dedup plugin.

## 0.4.5 — 2026-10-07

- wheel 的輪子卡依領域變化速度給重驗期限（30／90／180 天）。
  wheel cards get a re-check date by how fast the domain moves.

更早的版本（0.4.4 以前）看 git log。 · Earlier versions: see git log.
