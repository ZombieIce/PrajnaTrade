# #327 CI 独立基线（2026-12-14 01:22 UTC，非上线批准）

## 范围和身份

只读核对 #327、#218、#317，integration 385e869 → 3bad8a9（两者的 tests.yml / ml4t-research.yml / package-imports.yml blob 分别仍为 c718ba1 / ad93602 / 00fb6c3）。未改保护，不读真实行情。

既有 Actions pull_request attempt 1，数据取 /actions/runs/{run}/attempts/1、…/jobs 和 /actions/jobs/{id}/logs，不能只看 API head_sha，以下实际受测 SHA 来自三条 pytest lane checkout 日志。历史记录用来评估现状，不作为新候选的放行证据。

|PR 头|基线 → 实际测试合并提交|tests, ML4T, imports 运行编号|并行总墙钟|runner 分钟|结果|
|---|---|---|---|---|---|
|#324 6d04b66|5002ea8 → b00e694cd228a8073a69d9d7e83dcceefc43766a|49133263979, 49133263970, 49133264069|14:35|35.58|6/6 成功|
|#324 f503410|5002ea8 → e1b280921862506388340f6d9cbc68b0fb1dc888|49150907156, 49150907191, 49150907199|18:31|38.83|6/6 成功|
|#326 cf10bf4|385e869 → 3f04b06181c8881eb1c8ea9d1b57f36174e891c4|49188947397, 49188947210, 49188947208|16:14|30.58|6/6 成功|
|#325 4a530a4|385e869 → e2304bbb41582aa3c7832dc0f1997f11e108ac7b|49188955005, 49188954933, 49188954885|16:50|34.87|Ubuntu 失败，不可复用|

各行从最早 workflow.created_at 到最晚 job.completed_at；原始 runner 分钟是各 job.started_at 至 completed_at 的秒数之和 /60，非计费分钟，未按作业取整或加平台权重。以下 q/i/r/t 秒：workflow 创建至 job 开始（含调度与并发等待）；安装步骤（wheel 含构建，不含 venv 与 setup-python）；测试/导入/静检步骤；作业墙钟（含安装等，不含 q）。0 表示秒精度下在同一秒内，不代表未执行。上述运行均为原机制。

|头|pytest (isolation, macos)|pytest (fast, ubuntu)|fast suite with ML4T research dependencies|ruff|Python imports (editable)|Python imports (wheel)|
|---|---|---|---|---|---|---|
|6d04b66|29/22/809/846|29/24/490/526|2/26/667/701|28/1/0/6|2/21/0/28|2/21/0/28|
|f503410|3/23/1059/1108|2/22/439/469|2/25/648/680|2/1/0/8|2/23/1/33|2/24/0/32|
|cf10bf4|30/19/906/944|29/17/337/361|3/19/423/463|29/2/0/6|2/22/0/30|2/23/0/31|
|4a530a4|4/23/962/1006|3/20/427/454|2/22/527/556|3/3/0/10|3/17/1/35|3/22/0/31|

## 结论

* 4 组 macOS 各为 298 passed / 2 skipped。最慢两条一致，test_v2_scan_schedule.py::test_resume_only_thirty_after_seventy_durable_results 93.90–144.61s、test_v2_shadow_update.py::test_daily_clock_releases_only_new_windows_and_never_recuts_the_cycle 79.22–120.61s。Jobs 151141253348 / 151197320627 / 151319416956 / 151319274787 的 --durations=25 仅测到 30 个不同 node ID（含 setup），268 项没有单独分布。不能相加当成墙钟或直接报分片加速。
* 本机独立 archive 385e869 (与 f503410 同树) 和 3bad8a9 (与 cf10bf4 同树)，Python 3.12.16，PYTHONPATH=src，pytest --collect-only -m isolation -q -p no:cacheprovider，分别 298/2456、298/2487，隔离 ID 完全相同。把各日志中见到的每个 ID 耗时按单次日志先累加 setup/call/teardown 再跨可见样本取算术均值，按降序、同值 ID 字典序，逐一归入当前负载较小桶（平局先第一个）。30 个可见 ID 部分权重约 649.16/633.97 worker 秒；未知其余按 ID 字典序补给当前条数较小桶。385e869 以两份显式 ID 独立重新 collect，149+149、交集空、Counter 相加等于原 298。UTF-8 ID 按字符串升序逐行 LF（含最后一行）SHA-256 原 0cdc638cae62d5ff030df4c7507174a8b42d9190b842579a4c38fe6f57017fe1，两桶 1f05ee2bb988894857cd5277deecc8e44c746190669416af11386915df91295c、7e3795f0f4ca991635bfe1c6c2d03829aeb91665f15e4a0bc05f8d408e8f1df1。仅本机收集对照，未在两个 macOS runner 运行，不能替代 CI 全量。双作业需额外一个 macOS 槽位、重复环境和安装，xdist 并发上限从 4 到 8，配额、成本净值、分片实际耗时未测。建议先保留单 mac 全量，收集完整各测试耗时、分片实际执行 ID、重漏与失败聚合后再决策。
* 两个 Linux lane 都请求全部非 isolation，但 ML4T scripts/test.sh fast 另设 PYTHONPATH=src、禁写 pyc，安装 test,ml4t；基础 Ubuntu 安装 test。f503410 的 Ubuntu 2148 passed/12 skipped，ML4T 2153/10。tests/test_ml4t_decision_runtime_extra.py 4 个和 test_ml4t_research_extra.py 1 个用例，两模块在缺包环境 importorskip，本机 3bad8a9 收集可复核。历史未打印全套成功 ID，不声称其余测试环境等价。4a530a4 Ubuntu 151319274471 在 tests/test_v2_universe_plan.py:172 对子进程退出码的断言报 terminate called without an active exception，1 failed/2178 passed/12 skipped；ML4T 151319274097 却为 2184 passed/10 skipped。不能以依赖增强环境替代基础环境或放宽返回码；保留两条全量轨道。
* 四组 Ubuntu/ML4T/macOS 都命中 setup-python pip 缓存（Linux x64 Python 3.12.16 两条共用同 key；macOS arm64 Python 3.12.10，不同 key；依赖摘要来自 pyproject.toml）。仍需安装 17–26s。不要缓存已安装 venv 或替换干净目录 -I 安装验证；新缓存冷/热差额、传输成本未测。
* 原机制过期样本：#326 旧 7e7440b tests 49188478770 在 00:58:02Z 创建，01:02:36Z cancelled（mac、Ubuntu 被取消）；同分支新 cf10bf4 于 01:02:09Z 创建。旧 ML4T 49188478765 至 01:05:02Z 才成功，新提交后仍跑 173s；旧 imports 49188478758 已于 00:58:39Z 成功。只记旧机制作业状态，不当新机制取消或恢复证明。

## 候选对照及上线门槛

1. 低风险：同一最新基线的常规 README.md 修改、单一指标叶文件、两个映射叶并集、已知测试文件改动分别对照；核各自消费者、公共入口、契约、两种安装、两个 ML4T extra、真实 macOS isolation 均有通过证据。记录未选 ID 及原因；影子阶段仍跑完整，不能把计划当执行。
2. 高风险：真实 #324 f503410（含 pyproject、锁与契约）、#326 cf10bf4（含 docs/contracts）、#325 4a530a4（含 docs/contracts，反例）及 CI 改动、执行引擎、权限隔离均须完整。未知：陌生文件或未映射模块与 README 混改，另测增删、重命名双端、模式/链接、空或截断/不完整 diff、错误基线、映射测试缺失，全部回退完整。无可靠 checkout 或测试缺证须红灯，不能空绿。
3. 保留原六检查名，main push 与面向 main 的 #317 PR 按原有事件完整回归，不再给集成分支另加重复 push。新版在真实独立 PR 核对同 PR 过期取消、不同 PR 不串取消、固定候选单独保留；调度按当前 head/base/实际 merge SHA、workflow 文件、环境、范围、attempt 逐项匹配。原生失败须退出非零，首错/范围可追溯；未明暂停依赖基线合入，修复后重跑全套并全绿才恢复。固定补跑须可证明确切 checkout，不能仅靠漂移 ref 或旧成功。
4. 本记录未执行新 CI/测后计时/真实过期取消与恢复/新版实际分片/新依赖缓存；不可填假数字或视同切换通过。#327 PR 先全量、独立审核及接受对比，合入后证据齐全才允许启用；回滚优先独立 PR 强制 full 或回退规则，核六检查全量成功，再恢复相关合入。L3 仍需跨模块、双轴和四个人工节点；#317 保持 Draft。
