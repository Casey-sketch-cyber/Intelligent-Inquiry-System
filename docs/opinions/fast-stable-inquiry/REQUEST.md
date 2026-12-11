# 议题请求：询价全流程提速、抗误触稳定性与可靠停止控制

> 本文件按 `ai-workflow` 的 `skills/independent-opinion/SKILL.md` 规范编写，仅包含问题、仓库客观事实材料、用户原话与输出要求，不包含任何 AI 的分析、倾向或候选方案。

## 1. 问题

围绕本项目的核心业务流程：

> 在 IC交易网 搜索型号供应商 → 通过已登录的桌面 QQ 核验身份并发送询价 → 手动触发「收集回复」抓取聊天记录 → 用 DeepSeek 解析报价与生成回复建议 → 人工确认后发送跟进回复并导出 Excel 报表

需要从架构、代码实现与风险边界出发，回答以下三个问题并给出可落地的保证方案：

1. **快速询价发送的可行性与边界**：用户希望询价流程尽可能快，并具体提出“发送 4 家能否在 4 秒内发送完毕（约 1 秒/家）”的目标。该目标在当前桌面 QQ + IC交易网技术路径、身份核验要求与平台风控下是否可行？如果存在不可突破的物理/协议/风控边界，边界在哪里，在不牺牲发送准确性的前提下实际可达到多快，以及需要哪些改造？
2. **全流程稳定性与抗误触能力**：如何保证各功能稳定运行、实用性强，在客户日常使用发生误触（例如切换窗口、移动鼠标、最小化/遮挡 QQ、误关浏览器标签页、在 QQ 输入框打字、重复点击页面按钮等）时，不会出现系统直接停摆、无反馈或卡死？单机便携版与双机/虚拟机模式分别如何保障？
3. **停止控制的及时性与确定性**：当用户要求停止或暂停正在执行的询价、搜索、回复发送或收集回复时，如何保证系统及时响应、真正停下且界面状态与后台真实状态一致，不出现“让停止却停不下来”或状态回跳？

## 2. 事实材料

以下事实均基于仓库 `main@861dd59`（以及目前尚未合并的 PR #15 / #16 单机便携版与 `docs/standalone-delivery-review.md` 记录）：

### 2.1 当前进度与交付路线

- 核心架构与模块见 `docs/ARCHITECTURE.md`、`docs/PROGRESS.md`、`docs/TASKS.md`。
- 单机交付评审结论见 `docs/standalone-delivery-review.md`：首版采用 Windows 原生单机便携版（PR #15 / #16 待变基合并，后续拆分为 T22–T26）；局域网双机模式与 VirtualBox 虚拟机模式并存（见 `docs/dual-machine.md`、`docs/virtual-machine.md`）。
- 工作机实机已验证版本记录（`docs/PROGRESS.md`）：QQ `9.9.36.53644`，专用 Edge `158.0.4370.61`。

### 2.2 与发送及搜索速度相关的现有实现与配置

- **发送间隔与小时上限（代码硬约束）**：
  - `inquiry/dispatch.py:8-20`（`rate_delay`）：持久化读取 `send_attempt` 表，间隔硬下限为 `max(20.0, float(pacing.get("min_interval", 20)))`，每小时硬上限为 `min(60, max(1, int(pacing.get("max_per_hour", 60))))`。
  - `inquiry/runner.py:661-662`：每发出一家后设置 `self.next_send_at = now + random.uniform(max(20, min_interval), max(20, max_interval))`。
  - `settings.example.toml:16-19`：默认值 `min_interval = 20`、`max_interval = 45`、`max_per_hour = 60`。
- **搜索限速与页面等待**：
  - `inquiry/search_pacing.py:8, 20-26, 46-64` & `settings.example.toml:20-21`：跨进程持久化限速，默认 `search_min_interval = 30` 秒、`search_max_per_10min = 10` 次。
  - `inquiry/icnet.py:172-173`：加载搜索结果列表后固定 `time.sleep(1)`。
- **单家供应商询价路径中的显式等待与轮询**：
  - `inquiry/icnet.py:320-350`（`launch_qq`）：滚到图标后 `sleep(0.6, 1.5)` → hover 后 `sleep(0.4, 1.0)` → 点击并等待弹窗 `#qq_div button.jixuqq`（超时 5s）→ `expect_page(timeout=20000)`。
  - `inquiry/icnet.py:367-379`（`settle_origin`）：跳转域名等待最长 4s（步进 0.3s）。
  - `inquiry/runner.py:454-504`（`open_chat`）：已绑定且之前发送过的供应商先尝试 `qq.open_recent`；否则走 `direct_launch`（当前默认 `false`，见 `settings.example.toml:4` 与 `docs/TASKS.md:28`）或点击网页 QQ 按钮。
  - `inquiry/qq.py:154-174`（`wait_chat_change`）：等待会话标题变化且连续稳定 `1.5` 秒（纯数字 QQ 号等待 `6` 秒），步进 0.3s，默认超时 20s（未知跳转域名在 `inquiry/runner.py:533` 中超时 90s）。
  - `inquiry/runner.py:596` → `inquiry/qq.py:272-284`（`wait_layout_stable`）：等待发送按钮位置连续稳定 `1.0` 秒，步进 0.25s，默认超时 6s。
  - `inquiry/qq.py:194-210`（`verify_supplier`）：遍历资料卡 UIA 树核对公司名，资料缺失时最长等待 `4.0` 秒（步进 0.2s）。
  - `inquiry/runner.py:600` → `inquiry/qq.py:485-522`（`read_messages`）：遍历聊天记录 UIA 控件树检查是否已有近期同文询价。
  - `inquiry/qq.py:392-442`（`send_text`）：
    - UIA 后台路径（支持 `ValuePattern` 且非只读 + `InvokePattern`）：两次 `verify_supplier` + `SetValue` + 核对文本 + `Invoke` + 最多 10 次 × 0.2s 确认输入框清空。
    - 前台协助回退路径：`pause(0.8, 2.0)` → 再次 `wait_layout_stable()` → `human_click`（移动鼠标 + `pause(0.15, 0.35)` + 点击）→ `_focus_editor` 中 `pause(0.4, 1.0)` → `_paste_and_send`（剪贴板粘贴 + 最多 5s 确认非空 + `pause(1.0, 2.5)`）→ `_click_send`（再次 `wait_layout_stable(timeout=3)` + `verify_supplier` + `human_click` + 最多 3s 每 0.4s 确认清空）。
  - `inquiry/runner.py:679-688`：发送成功后最多循环 8 次 × 0.35s 读消息以记录 `inquiry_message_id` 锚点。

### 2.3 与稳定性及误触相关的现有实现

- **前台焦点与遮挡处理**：
  - `inquiry/qq.py:33-40`（`require_assisted_foreground`）：非隔离模式（单机）下，若未开启 `FOREGROUND_ASSIST`、QQ 最小化或 QQ 不在前台，抛出 `DesktopDeferred`。
  - `inquiry/qq.py:246-269`（`human_click`）：点击前核验坐标最上层窗口为 QQ 且控件未移动，否则返回 `False`。
  - `inquiry/runner.py:259-275`（`send_in_order`）：当 `inquire()` 返回 `None`（即捕获 `DesktopDeferred` / `SelfcheckDeferred`）时，把当前供应商放回队首并 `self.idle(30)` 后重试。
- **输入框草稿与会话切换**：
  - `inquiry/qq.py:412-413, 436-440`：检测到输入框已有其他内容时拒绝覆盖并暂停/报错。
  - `inquiry/qq.py:337-370` & `inquiry/runner.py:635-651`：点击发送期间或之后若会话被切换或未确认清空，抛出 `SendUncertainError`；`inquire()` 捕获后将 `self._stop = True`，停止整批后续发送，且禁止自动重发。
- **自检与单机持久化队列现状**：
  - `inquiry/selfcheck.py`（T07 已合并）：检查 QQ 常驻控件与会话窗格控件，目前仅在 `worker` 隔离模式下接入 `inquiry/runner.py:598-599` 和 `inquiry/dispatch.py:54-63`。
  - `ui/server.py:471-500`：单机模式 `/api/run` 直接 `spawn` 运行 `main.py`，尚未接入 `inquiry/jobs.py` 的持久化队列（已在 `docs/standalone-delivery-review.md` 中拆为 T22、T23）。

### 2.4 与停止控制相关的现有实现

- **停止信号机制**：
  - `ui/server.py:534-544`（`/api/stop`）：当 `run_state()["running"]` 为真时写入 `data/stop.flag`（`STOP_FILE`）；双机工作机同时置 `isolation.MANUAL.set()`；将 `outbox` 中 `queued` 改为 `deferred`。不操作 `collection.py` 的状态。
  - `inquiry/runner.py:124-133`（`stop_requested`）：轮询 `STOP_FILE.exists()`，一旦检测到存在就立即调用 `STOP_FILE.unlink()` 删除文件并设置进程内 `self._stop = True`。
  - `ui/server.py:152-167`（`run_state`）：返回给前端的 `"stopping"` 字段（`ui/server.py:159`）由 `STOP_FILE.exists()` 决定。
- **阻塞点与 `cancelled` 传递现状**：
  - `inquiry/icnet.py:165, 172`：`page.goto(..., timeout=60000)` 与 `page.wait_for_selector(..., timeout=30000)` 执行期间不检查 `cancelled`。
  - `inquiry/icnet.py:320-379`：`launch_qq`（`expect_page(timeout=20000)`、`btn.first.wait_for(timeout=5000)`、多处 `time.sleep`）与 `settle_origin(wait=4)` 未接入 `cancelled`。
  - `inquiry/runner.py:596-597`：`qq.wait_layout_stable(self.win)` 无 `cancelled` 参数；`qq.verify_supplier(self.win, company, name)` 此处未传入 `cancelled=self.stop_requested`（`inquiry/runner.py:490` 传入了）。
  - `inquiry/qq.py:392-442`（`send_text`）、`inquiry/qq.py:314-370`（`_paste_and_send` / `_click_send`）、`inquiry/qq.py:659-682`（`_click_recent`）：内部 `pause(...)` 与轮询等待均未接入 `cancelled`。
  - `inquiry/runner.py:196, 241`：停止退出循环后，仍会执行 `report.build(...)`。
- **收集回复的独立停止机制**：
  - `inquiry/collection.py:78-84, 123-126`：收集回复使用独立的 `data/collection.json` 状态机（`pause()` 置 `pausing`/`paused`），与 `/api/stop` 分离。

### 2.5 仓库现有相关决策与红线记录（供核对）

以下记录目前写在 `docs/TASKS.md` 与 `docs/DECISIONS.md` 中（由此前审查/开发流程登记，如与本次用户目标存在冲突，需明确标出并交由用户拍板）：

- `docs/TASKS.md:12-20` 红线：不自动识别/绕过验证码；不用代理池/多 QQ 轮发；不随机改写话术；不调高发送上限（最短间隔 20 秒、每小时 60 次）；不由大模型直接看图操作界面。
- `docs/DECISIONS.md:20`（2026-11-19，claude）：只用一个 QQ 号，保持每小时 60 次、最短间隔 20 秒的发送上限；提速依靠减少重复搜索和无效操作。
- `docs/TASKS.md:28, 33, 34` 已有待办/待确认相关任务：T03（QQ 链接直开）、T08（Edge 策略放行 QQ 协议）、T09（发送待核实项自动复核）。

## 3. 用户的意见和硬约束

- **用户（2026-12-10）**：
  > **核心流程**：在 IC交易网 搜索型号供应商 → 通过已登录的桌面 QQ 核验身份并发送询价 → 手动触发「收集回复」抓取聊天记录 → 用 DeepSeek 解析报价与生成回复建议 → 人工确认后发送跟进回复并导出 Excel 报表。
  >
  > 我的目的是要这个流程要快（特别是询价的时候能否快速发送，比如发送4家，4秒内就能发送完毕，一秒一家这样是否可以）和各个功能使用稳定，使用性要强，不会说因为客户误触了什么就不工作了，或者让停止的时候又不停止，你把我这个要求上传到github，让claude看看能怎么去保证达到这个目标

## 4. 输出要求

请 Claude 审阅本请求并给出系统性的评估与设计方案（如按 `ai-workflow` 的 `skills/independent-opinion/SKILL.md` 进行多 AI 协作，可先提交 `docs/opinions/fast-stable-inquiry/claude.md` 阶段一，再决定是否邀请其他 AI 独立出方案后合成；也可结合当前 PR #15/#16 与 T22–T26 路线统一规划）：

1. **逐项给出明确结论**：
   - “4 家 4 秒内发完（1 秒/家）”能否达到？受限于哪些因素（QQ 客户端与 UIA 延迟、IC交易网唤起链路、身份核验、腾讯 QQ 风控与既有 20s/60次红线）？实际可实现的速度目标是多少，分阶段如何提速？
   - “客户误触不罢工 / 全流程高稳定性与强实用性”需要怎样架构与交互保障（分别覆盖原生单机模式与双机/隔离模式）？
   - “让停止就立刻可靠停下”如何彻底修复现有停止链路中的所有卡点与状态不一致？
2. **与现有路线图整合**：明确哪些需求与现有任务（T03、T08、T09、T10、T22–T26）重叠，哪些需要新增任务卡、优先级顺序与验收标准（含需实机验证项）。
3. **列出需要用户拍板的取舍**：例如发送速率上限是否突破既有红线及其风控后果、单机运行期间客户操作电脑的边界（前台协助 vs 桌面隔离/虚拟机）、身份核验强度与速度的平衡等，用数据和事实写清利弊，由用户决定。
