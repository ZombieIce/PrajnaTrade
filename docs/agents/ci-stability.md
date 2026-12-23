# #427 · 2026-12-18 CI 首轮与恢复

Refs #327 #346 #349 #407. 独立工程专项，用户另行指定的非 Dot 会话。基线 main 64c7bfb，独立于 #414 和 #419–426 业务线。仅工程元数据和离线合成测试。不接管业务票，不接触个人研究目录、行情或正式 Validation。不购置资源、不调整保护、不改变必需检查。以下为实施前提案，正式门禁、Ready 与合入须另行确认。

## 基线与故障分类

截至 2026-12-18 01:11:26 UTC 创建的最近 35 组完整事件，从 [49772154946](https://github.com/ZombieIce/PrajnaTrade/actions/runs/49772154946) 至 [50198998061](https://github.com/ZombieIce/PrajnaTrade/actions/runs/50198998061)。每个事件和 head 唯一匹配 tests、ML4T、imports 三条工作流，逐作业按 attempt 还原，包含失败。首轮全绿 18/35 (51.4%)，重跑 13/35 (37.1%)，最终全绿 27/35。首轮从最早创建至最后结束 p50/p95 848/1025 秒，含重跑和等待 921/4007 秒。未取整 Runner 首轮 1547.72、增量 385.43 分钟。首轮最后结束 Ubuntu/Mac 汇总/ML4T 各 13/13/9 次。

- 14 组首轮有 Mac 分片失败。18/18 失败分片同时出现镜像和包摘要差异，52/52 成功分片两项一致。两种标准镜像 20261207.0551.1 与 20261215.0569.1 混用。现有运行时检查必拒此差异，旧日志只有 ValueError，无法追认每个抛错点或拆分两个变量的因果。保持严格指纹，CPU 数例外仅限现有覆盖规则。
- 首轮 Ubuntu 与 ML4T 各 3 个用例失败，部分与 Mac 重叠。历史哈希命中 Universe 两例、daily_actions、observed sync、workspace setup。重跑再命中 daily_actions 一次，以及 #424 同一 native ETF Validation 合成用例三次。旧哈希无法证明断言、环境、子进程退出或超时。最长 Ubuntu 作业 3979 秒。重跑转绿不算根因修复。
- #407 同树三对单机/双机 Mac 用时 20:12/10:26、19:50/15:33、16:30/11:45。#408 同候选全部工作流从首作业启动 20:46/14:35。当前窗口成功双机首轮端到端中位 846 秒，成功单机恢复尝试从首作业启动中位 1173 秒，样本有偏，不作配对。重跑中已通过 Ubuntu/Ruff 再跑共 127.55 原始分钟，是潜在节省上限。

## 最小改动和验收

1. P0 复用 ci.py、ci_mac、isolation observer 和进程组治理。在合成故障下输出阶段、固定分类、用例哈希及允许的差异字段，禁止原文及参数。超时必须非零、清理自有进程组、不得签发覆盖。先验证失败再走 Draft。自动回退仅限同轮、执行前确认环境分歧，另起一次完整原生单机并重验全部 ID。任何测试红灯、来源变化、缺失或损坏、取消都拒绝。保留 Ubuntu/Ruff 结果，禁止跨轮拼接。门禁切换前需独立演练。
2. P1 先离线回放真实失败，影子报告 main PR 选测及同 PR 取消资格。历史漏检为零且有低风险正例才建议试点。高风险、未知、正式、重跑、main push 全量，保留 ML4T 独有与兼容性探针和历史失败模块，不开启削减。
3. P2 按最后检查完成时间估算重平衡、缓存和同树复用上限，未证实收益不部署。上线前重新做三组同条件交替单/双机，统计六检查、失败成本和重叠。目标是后续 35 组零环境错配导致的人工重跑、零误绿、零泄漏、含恢复 p95 下降且原始分钟不增加。未达标不切换。
4. 每阶段用独立 Standards / Spec 审核同一 SHA，完整 CI、实际候选树和主线回归各自留证。回滚通过审查撤回对应阶段，保留全量。环境事件可经授权对新运行使用已有 PRAJNA_MAC_MODE=single，禁止拼旧回执或反复重跑。

## 核对方法和逐组记录

GitHub Actions runs 按创建时间逆序，取上界在内的最后 35 组（28 PR、7 push），
排除独立试验。核对每组 event + head_sha 仅对应一套三个工作流。
表中列 tests 的 run ID 与事件 head 前缀供定位，不能据此复用受测树。
按各 run 的 jobs?filter=all 分轮，排除 skipped 内部任务，用最后完成的首轮
作业标记关键路径。墙钟含排队，失败结束也计，终轮列含人工等待。
原始占用按所有实际 job 完成减启动求和，重复列只统计首轮已绿的 Ubuntu fast
及 Ruff 在恢复中的占用。时间单位均为秒，p95 取向上整秩，第 34 个。
首红列不重复计算 Mac 汇总连带失败。

| tests | head | 首轮墙钟 | 至终轮 | 首轮占用 | 追加 | 重复 | 最迟 | 首红 | 最终 |
|---|---|---:|---:|---:|---:|---:|---|---|---|
| 50198998061 | e074c33 | 996 | 2370 | 1824 | 1943 | 625 | ML4T | Mac | red |
| 50187141410 | ffd5c8e | 4007 | 4007 | 5924 | 0 | 0 | Ubuntu | Mac,Ubuntu | red |
| 50184356533 | 1dbc678 | 885 | 885 | 1935 | 0 | 0 | ML4T | Mac | red |
| 50183364578 | 64c7bfb | 747 | 2088 | 2186 | 2045 | 825 | Mac | Mac | OK |
| 50133447787 | 61eaaae | 900 | 900 | 2762 | 0 | 0 | Mac | OK | OK |
| 50124858788 | be81031 | 1025 | 2342 | 2743 | 1771 | 632 | Mac | Mac | red |
| 50120265773 | a2b0a38 | 834 | 834 | 2910 | 0 | 0 | Ubuntu | OK | OK |
| 50120223322 | b037c62 | 849 | 2556 | 2323 | 2236 | 767 | Mac | Mac | red |
| 50101496697 | a384aea | 954 | 3326 | 2691 | 2313 | 958 | ML4T | Mac | red |
| 50086585432 | b84c98e | 776 | 3038 | 2241 | 2102 | 936 | Ubuntu | Mac | OK |
| 50081715715 | 14c5b13 | 967 | 967 | 3018 | 0 | 0 | Ubuntu | OK | OK |
| 50079735392 | 7e7c43e | 751 | 2424 | 2106 | 1872 | 648 | Mac | Mac | OK |
| 50027934883 | 82446c4 | 799 | 4341 | 2258 | 2296 | 6 | Mac | Mac,Ubuntu | OK |
| 50017105871 | 29b2061 | 949 | 1955 | 3100 | 740 | 0 | Ubuntu | ML4T | OK |
| 50000443333 | b736915 | 788 | 788 | 2709 | 0 | 0 | ML4T | OK | OK |
| 49995150025 | 4347a99 | 804 | 804 | 2938 | 0 | 0 | Ubuntu | OK | OK |
| 49994408965 | 46bf8d5 | 801 | 801 | 2855 | 0 | 0 | Ubuntu | OK | OK |
| 49973086252 | 0bc12b1 | 752 | 1591 | 1567 | 1445 | 663 | Ubuntu | Mac | OK |
| 49970338826 | 53fa586 | 909 | 909 | 2881 | 0 | 0 | ML4T | OK | OK |
| 49969772188 | 5f82cf1 | 801 | 801 | 3024 | 0 | 0 | Mac | OK | OK |
| 49967896692 | 38721ee | 977 | 977 | 3106 | 0 | 0 | Ubuntu | OK | OK |
| 49955606934 | 431b140 | 919 | 1947 | 2260 | 1972 | 935 | ML4T | Mac | OK |
| 49954502681 | eb77cd1 | 677 | 677 | 1884 | 0 | 0 | ML4T | Mac | red |
| 49950695354 | affe51b | 750 | 1456 | 2420 | 621 | 0 | Mac | ML4T | OK |
| 49946539758 | e501a4d | 846 | 846 | 2859 | 0 | 0 | Ubuntu | OK | OK |
| 49943988635 | 656a2ee | 860 | 860 | 2831 | 0 | 0 | Mac | Ubuntu,ML4T | red |
| 49861260569 | 5cb17cc | 752 | 752 | 2330 | 0 | 0 | Ubuntu | OK | OK |
| 49808561253 | 28c4f1a | 860 | 1956 | 1707 | 1770 | 658 | ML4T | Mac | OK |
| 49799038860 | ccc2797 | 980 | 980 | 2517 | 0 | 0 | Mac | OK | OK |
| 49795902316 | 5d77298 | 848 | 848 | 2784 | 0 | 0 | Ubuntu | OK | OK |
| 49795378818 | 7460672 | 841 | 841 | 2967 | 0 | 0 | Ubuntu | OK | OK |
| 49792534613 | 0224100 | 784 | 784 | 2460 | 0 | 0 | Mac | OK | OK |
| 49786615778 | 5a1b9dc | 907 | 907 | 2949 | 0 | 0 | ML4T | OK | OK |
| 49783355887 | 4c7669a | 921 | 921 | 2997 | 0 | 0 | Mac | OK | OK |
| 49772154946 | bd6828a | 846 | 846 | 2797 | 0 | 0 | Mac | OK | OK |

## 诊断和恢复契约

对照每轮 mac_plan 与两片同次日志的 image 和 packages_sha256，
按 JUnit classname + 双冒号 + name 的 SHA-256 匹配仓库公开用例。
分类只用于排障，不授权自动重跑。日志中未知类型维持 unknown。
首次失败的哈希前缀及位置如下。

| 运行 | 身份 | 复查结论 |
|---|---|---|
| 49950695363、50017105838 | d5878dac、28634014 | ML4T Universe 两个不同用例。包括冻结缺失策略和合成跨期筛选，保留退出码和业务断言 |
| 50027934883、50124858788 第 2 轮 | bf20eddd | Ubuntu daily_actions 同一除息测试。含 CLI 退出码、现金和收益断言 |
| 50187141410 | 7bf2ad13 | Ubuntu observed sync 取消与恢复。执行步骤 3838 秒，存在同步等待，未证实卡点 |
| 49943988635、49943988628 | a84742eb | 两种 Linux 环境都命中同一 workspace 安装测试 |
| 50101496697、50120223322、50198998061 第 2 轮 | ad29e65d | #424 的 test_installed_freeze_locked_risk_and_external_etf_and_batch，查受测树 3715511。保留原用例，具体断言或 60 秒子进程边界待取证，未操作正式验证 |

执行阶段采用 30 分钟硬限，原生收集 5 分钟，映射收集沿用 120 秒。
首轮正常 Linux 与分片样本均在 18 分钟内，恢复单机留出余量。
Ubuntu 和 ML4T 作业外限 36 分钟，导入 10 分钟，Ruff 8 分钟，Mac 沿用
45/35/10 分钟。执行中每 5 分钟仅报告阶段及已用时间，不能据此认定进度。
超时、中断和残留拒签，清理范围仅限持有未回收组长的自身进程组。
JUnit 固定前缀是排障提示，返回码断言仍归 assertion，无法从中还原子进程原因。

### 待演练的同轮回退（未接入）

1. 沿用冻结计划和两份绑定。分片在通过来源、工作流、计划、安装规则验证后，
   仅在测试启动前遇到允许的运行环境差异才可返回单独的“未执行”证据。
   该证据绑定 run、attempt、tested、tree、计划摘要、角色和实际指纹，
   由独立输出锁摘要。不得通过解析日志或捕获通用异常生成。
2. 等待两片完成。每片必须是上述证据或完整有效的成功回执，至少一片有差异。
   对已执行的片仍做完整的逐项验证。任一红灯、缺片、取消、重复、来源异常、
   执行后差异均终止。信号不全时保持红灯，不得把失败状态改成成功。
3. 仅触发一次同轮新 Mac，重新独立收集，对比原冻结 ID 与收集跳过，
   使用新机器自身严格指纹运行全量，校验三阶段、JUnit、sentinel 和执行后源码。
   原汇总校验完整分支证据，只使用该全量覆盖，不拼接片段。Ubuntu 和 Ruff
   保持独立。禁止递归恢复。对一片已执行的情况，等待成本仍可能很高。
4. 先在隔离试验中注入双片差异、单片差异、另一片断言失败、陈旧凭据、
   取消、超时及恢复失败。对照默认单机、现行双机和带恢复双机的全部等待与占用。
   本 PR 不创建恢复任务，既有全轮恢复要求继续生效。

关联 [CI 入口](ci.md)、[历史对照](ci-isolation-experiment.md) 和 [专项](https://github.com/ZombieIce/PrajnaTrade/issues/427)。

## 首次托管诊断与 #424 可选失败信息

[#428 中间候选运行](https://github.com/ZombieIce/PrajnaTrade/actions/runs/50207291748)
受测 87a6d0d8，父提交 64c7bfb、f817bf7。两片在 runtime_check 同时报告
image,packages，planner 20261207.0551.1、两片 20261215.0569.1。
这是新的直接拒绝证据。未将该结果外推为每条历史 ValueError 的原因。

#424 负责合成用例的私有 recorder。本阶段仅消费 p424_native_etf_cli_v1。
仅 mac 轨道、pytest 非零、首个错误属于唯一且精确匹配的批次用例、
唯一无矛盾失败状态和唯一合法属性才附加 native_etf_cli_failure_v1。
重建最多 25 项有序阶段前缀，输入最多 4096 字节 ASCII，仅输出固定阶段、
0–120000 毫秒、限定退出值和失败类别。缺失、歧义和非法值只保留原失败。
成功无附加输出，不授权重试或改变退出码。这里只用合成 XML 和测试子进程验证，
与业务分支实际联调待双方合入基线后另验。

## #427 第二阶段候选 · 自适应预检（默认关闭）

本节替代上面的第三台 Mac 草案。[隔离演练 #434](https://github.com/ZombieIce/PrajnaTrade/pull/434)
使用旧树，双机匹配 829 秒，自然错配后由 A 全量 1229 秒。两臂均验证 364 项，
实际占用分别为 1262 和 1284 作业秒。纯单机对照的准入失败，整轮红灯。
旧日志只能确定守卫拒绝，无法区分实际争用和取证异常。
保留 [#431](https://github.com/ZombieIce/PrajnaTrade/pull/431) 和 #434 为一次性证据，均不合入。

### 运行边界与回滚

- 本候选独立于 #428。配对、全量 CI 和审核条件满足前须保持 Draft，禁止启用或合入。
  本候选需单独审查 Mac 作业内置令牌的 Actions 只读权限变化。仅交换步骤显式使用该令牌。
  关闭变量仍保留工作流中的作业权限声明，完全撤销需撤回相应工作流提交。
- 默认沿用 #428。只有 PRAJNA_MAC_ADAPTIVE 明确为 enabled 且 PRAJNA_MAC_MODE 为空，
  同仓向 main 的 PR 或 main push 首轮才可采用自适应路径。保留六个稳定检查名。
  既有单机开关、后续 attempt 和其他来源保持原路径。未改 Ubuntu 快测、Ruff、ML4T、
  两种安装、选测、并发、测试预算或任何业务断言。
- 启用后 mac_plan 在 Ubuntu 校验事件、合并双亲和全量计划并绑定此次执行。
  两个标准 Mac 并行冷安装。A 独立收集并冻结清单，B 提供身份。双方在执行前交换
  run 与 attempt 限定的只读凭证，最多等待三分钟。仅自适应作业外限 40 分钟，
  包括独立收集和交换。pytest 仍限 30 分钟，卡死或超时拒绝。
- 同源、同树、同一工作流和相同安装规则是前提。沿用 CPU 数只影响计时配对的规则。
  在 macOS 26 ARM64、Python 3.12 支持范围内，除 CPU 外仅 image 或 packages 差异
  可令 A 在收集原机跑一次完整清单，B 只签未执行凭证。没有第三台 Mac 或注入入口。
  匹配才分片。所有其他漂移、缺证、冲突、取消和真实测试失败均阻断。
  汇总重新核对计划、双向输入摘要、两端独立输出、决策、JUnit、逐 ID 三阶段、
  允许的收集跳过及原生哨兵。不得拼接其他 attempt 或已失败的片。
- 通过授权后，清除新变量可使后续运行回到原策略。现有单机开关具有优先权。
  运行中不切换变量。若误绿、证据泄露或覆盖缺失，立即阻止采纳，保留失败事实，
  按授权回滚。坐席、分支保护和付费方案不变。

### 启用前验收

1. 截至 #436 同条件有效配对 **1/3**，后续结果见 [#427](https://github.com/ZombieIce/PrajnaTrade/issues/427)。按[实验协议](ci-isolation-experiment.md)在授权额度内
   一次只排一对，顺序为单→双、双→单、单→双。独立 Draft、相同受测树、镜像及包、
   CPU、worker 和安装规则，双片必须实际重叠。每臂前由独立协调者使用
   scripts/ci_346_gate.py 检查全仓 Mac。只输出固定分类，无法判定则不启动。
   该守卫只供实验协调，不能在生产中因有另一条业务 PR 而阻断正常任务。
2. 分别量取排队、安装、准备、交换、执行、审计和作业秒数。自然回退单列。
   单机对照不得用自然回退、手工恢复、历史基线或注入代替。每次中断仍计成本。
   以独立常规 CI 核对六项全量和关键路径。若收益或空余容量不足，维持原策略。
3. 错配、超时、取消、断言、恶意凭证、陈旧父提交、缺报告和来源变化须按预期拒绝
   或仅在许可错配下原机全量。待同一候选独立 Standards 与 Spec、托管完整 CI、
   上述正确性与配对证据均满足后，另请用户决定是否启用。

### 启用后观察

从实际启用事件开始连续统计 35 组常规事件，按三条工作流和实际 attempt 去重。
分别记录六项首绿率、人工重跑率、环境原因、首轮与含等待恢复的 P50/P95、
原始 Runner 分钟与按作业取整分钟、覆盖集合及异常。取消、缺证和争用单列，
不替换失败样本。复用本页 35 组基线口径和最邻近上秩 P95。目标为零环境错配
人工重跑、零误绿、零泄露、含恢复 P95 低于 4007 秒、原始总分钟不高于
1933.15。对比需注明测试库存和业务结构变化。未达标暂停扩大使用并提出回滚。


### 本轮授权的托管证据

[单机与双机对照 #435](https://github.com/ZombieIce/PrajnaTrade/pull/435) 首次完成一对。
临时受测树 17ba084f，核心执行代码与本候选一致。镜像、架构、Python、包摘要、
三核与三个 worker 一致。两臂均通过 369 项，逐 ID、阶段摘要和两个收集跳过相同，
两片重叠 506 秒。单机 1262 秒、双机 629 秒，墙钟减少 633 秒。
含辅助作业的原始占用从 1250 降至 1183 秒，逐作业取整均为 23 分钟。
只有一对，不能推定长期收益或完整六项检查的提速。#434 的自然错配另作正确性证据。

[补充对照 #436](https://github.com/ZombieIce/PrajnaTrade/actions/runs/50259402938)
在首臂准入记录 inconsistent_snapshot。实际竞争、网络和 HTTP 错误各有独立分类，
此记录只能确认快照未通过完整性校验。事后空队列无法还原当时具体字段。
两个 Mac 作业和全部后续臂跳过，Linux 占用 21 秒。依授权失败即停，不补跑。
本候选再细分缺页、重复 ID、缺失作业、状态与标签等固定原因，只经本地合成测试，
不更改拒绝条件。需另行解决对照缺口后才能考虑上线。

### 队列准入修复

#436 失败步骤发生于 08:44:00–08:44:01 UTC。回查 08:42:14–08:45:00 的运行，
仅该演练新建。旧日志将列表、计数、标识和作业可见性错误归入同一类，
没有保存拒绝分支或当时的响应，无法事后断言具体是哪一个字段。
本地复现两种明确缺陷：一次短暂的记录数不匹配直接终止试验，以及作业页
不完整时先报缺行而掩盖返回页中的真实竞争。无法将单一假设当作历史事实。

现在先检查页面中可见作业。仅在运行列表为空或只见本次运行、
没有已知外部运行且总数与行数不符时，丢弃观测并重新从第一页读取。
最多四次只读观测，间隔三秒；连续两次检查五种活动状态均完整且无冲突才可准入。
对真实竞争、外部运行缺页、作业缺失、身份重复、未知状态、响应损坏、
超时或网络异常直接拒绝。瞬时错位仅输出固定状态和数量方向，禁止输出 URL、
响应或令牌。此机制只控制隔离试验，不能启动、重试或取消任何 workflow。
回滚可撤回此守卫修复，恢复单次快照拒绝。试验期间仍须独立监控后续竞争。

### Native timeout diagnostics

An observed Mac isolation run may print `native_timeout_v1` alongside the existing failed
check **only** for a pytest call timeout. Neither the hint nor its absence changes the verdict:
a failed case or missing coverage receipt still blocks. No additional workflow, retry or budget
is introduced. Raw JUnit, command lines, test names, results and paths are not published.

The fixed command category and original integer timeout budget identify only what was observed;
unknown commands use `unknown`, unavailable numbers use `null`. The participating fixture
helpers accumulate wall seconds for installation, setup preflight, data, preview/preparation,
strategy and result readback; absent phases mean **unobserved**, not zero. These are whole
command spans, not internal sandbox-only or engine-only measurements. `wall_s` / `cpu_s`
cover the test worker from setup until the failure; `cmd_wall_s` / `interval_cpu_s` measure
the original timed-out helper invocation when available. CPU includes the worker and children
reaped during the interval, not exact per-child accounting. Whole seconds are bounded (wall:
1,800; CPU: 28,800); an out-of-range measurement is unknown, not a larger allowed budget.
An unavailable observation never substitutes for an execution or its exception. Inconsistent
intervals suppress the hint: individual subspans cannot exceed their matching case totals;
the sum of separately rounded phase wall times gets a rounding allowance. CPU may exceed wall
time, so those two clocks are not cross-validated.

For an instrumented synthetic installed ETF run, the optional `etf_stages` field
reports only fixed operator-side stage buckets. Each pair is [calls entered,
exclusive elapsed milliseconds up to the last observed transition]. Nested
integrity checks, history construction and worker exchanges are not charged
twice; exchange measures operator wait, not child CPU. The three ledger labels
follow the operator's fixed candidate → monthly comparator → hold comparator
order, not strategy names. Sealing and persisted result reads have separate
buckets. The named and legacy access guards remain in place on every call;
counts describe instrumented invocations, not distinct permission decisions.
`active` is the last unfinished stage (if any); uninstrumented intervals and
the unfinished tail are not imputed. Absence is unknown, never zero or a pass.
Only the two existing synthetic operator fixtures opt in. A private temporary
counter buffer is published after each transition; the operator consumes and
closes its descriptor at startup, before creating any restricted worker. No
arguments, path, return value or traceback is sampled or serialized.

The same synthetic instrumentation covers independent ETF resume and compare
commands. `etf_completed_v1` merges exits with code zero from passing cases
by command only (count, total wall milliseconds, and the same fixed stage
counts/milliseconds). It does not identify cases, equate exit zero to research
acceptance, establish a percentile or change any gate. A restore entry means
the operator actually entered the persisted receipt reader, not merely that a
resume was requested. A timeout still uses the separate failure-only hint.

For #446, legacy and named projection entries are distinct. Reader buckets
mean a call entered the daily or member reader, not a completed disk read.
The two member layouts share a reader: only a matching successful synthetic
preview in that fixture supplies the public layout label, after the normal
run's layout check. No match means unclassified, not a fallback. Raw helper
calls without a parsed preview likewise cannot infer a layout. Identifiers
are never included in the observer environment or its bounded output.
Exclusive integrity buckets distinguish Grant owner/record/parent checks,
named rights, origin, directory binding, withdrawals, expiry and member
target checks; the generic guard bucket now excludes those instrumented
children. Neither older totals nor counts are directly comparable after
splitting a bucket. Missing observations remain unknown.
