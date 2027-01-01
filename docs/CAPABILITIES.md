# PrajnaTrade 现有功能与使用边界

[中文快速开始](../README.zh-CN.md) · [操作与目录](workspace-setup.md#named-research) · [四模块分工](architecture/v2-overview.md#four-module-target) · [维护记录](#9-如何保持清单与-main-一致)

## 主线单包

[#478](https://github.com/ZombieIce/PrajnaTrade/pull/478) 已将四模块合入主线。[主线回归](https://github.com/ZombieIce/PrajnaTrade/actions/runs/52958763406)覆盖安装、导入和工程测试。实际业务范围见下表。合入不更新现用安装、账户或预约。

| 研究任务 | 单包入口 | 已验证范围与缺口 |
|---|---|---|
| 运行个人研究 | `prajna-discovery` 的 `run`，选择股票或 ETF 工作区 | 真实历史 Development 窗口已验股票原价回测和 ETF 策略、月度等权、买入持有三账。原价结果不能当作完整含息收益。 |
| 查结果、核输入 | `show`、`audit` | 保持研究名、工作区、账户和参数一致。普通查看不读行情正文。显式审计另核历史与输入。旧版报告用原安装查看。 |
| 比较因子、调整策略 | `compare`、`--factor-id`、`--strategy` | 因子定义与研究评分分开，外部 ETF 策略使用仓外包。可选 ML4T 研究视图只提供已完成股票开发窗的受限收盘价。 |
| 接入与维护数据 | 已配置的本地入库计划，`update`、`month`、`backup`、`restore` | 支持离线材料和按版读取。独立库的通达信、Quark 实测不等于本包已接管生产采集。分红记账能力也不证明全池财报、行业、股本和实施公告已齐。 |
| 独立验证、影账与看板 | `--mode validation`、`start-shadow`、`advance`、`after-close`、`board` | 合成流程已验。分钟观察只估值，双账须核共同收盘。真实留出、生产行情、现用账户和无人值守调度均未切换。 |

**ETF 与影账：按证据选用**
- **基本盘（#438）**：合成命名研究核过外部策略的权重上限、再分配及不可行输入，也核过折算待处理时三账中断恢复与未中断结果一致。独立安装可预览已冻结的具名研究、复读与回切，不更改现用入口。预览缺窗即拒绝，不自动入库。真实折算日、私有策略或另一个新工作区仍需对应数据与权限。
- **ETF 含息（#416）**：原价研究不变。另有[显式历史含息试算](workspace-setup.md#named-research)，仅限 ETF Discovery。一次本地真实历史窗口已按登记份额独立核对三账应收及模拟派付，中文路径中断后可续原账。不证明历史当时可知、实际可成交、卖出后派付或券商到账。合成离线已审核公告材料可按具名 Data 计划收录、去重、补差及读回旧版本；缺覆盖、冲突或撤回不能作为零分配，迟于登记的实施公告不回溯记账；已审核的未来登记日可收录但不提前锁权；延窗覆盖登记日后按当日模拟持仓登记，漏登记日或除息日拒绝。金额更正沿用原登记份额，变更事件日期仍待支持。历史公告不能替换严格前向版本。不是自动解析任意 PDF、外部采集或严格成交验收。
- **具名影账（#418）**：合成例核过跟踪账与对照账按首个未结日推进、重启和并发同日不重结；十策略容量例中账本独立、同一报价共享，GET 查看不写账。十对合成同期账已逐行对照，支持状态筛选、搜索、排序和详情；本地账户控制的暂停与恢复不等于网页修改账。普通 GET 看已结账，不取行情；另有显式只读盘中估值命令，不写业务账。同一离线 ETF 窗的停牌与价格筛选复用一次只读目录连接，保留各自校验；合成批结验证不等于生产性能承诺。不是十组真实验证或节后交易日实测。

**个人研究**　数据在入库时清洗、核对和版本化。覆盖内按名运行，换窗、缩池和改参复用已有数据。计算只读所需范围和预热，仍核当前权限、版本、时点与留出边界。受信记录与账户独立，恢复账户不能重置用样。数据湖备份不含账户和受信记录。活跃 WAL 库用 SQLite 在线备份，勿单拷主文件。详见[工作区准备](workspace-setup.md#single-package-workspace)。

## 历史安装与证据

旧安装继续用匹配版本的程序和资料恢复。查阅[旧包源码](https://github.com/ZombieIce/PrajnaTrade/tree/e2f75325c45cf3e5c5ea6e487fe802cdcffbe344)、[旧版安装](https://github.com/ZombieIce/PrajnaTrade/blob/86de436d340a5fa01d1a86ab5e7bce239a87b88c/docs/workspace-setup.md#v2-workspace-setup-172)、[旧契约](https://github.com/ZombieIce/PrajnaTrade/tree/86de436d340a5fa01d1a86ab5e7bce239a87b88c/docs/contracts)、[旧技能](https://github.com/ZombieIce/PrajnaTrade/tree/86de436d340a5fa01d1a86ab5e7bce239a87b88c/.github/skills)前先核对实际版本。历史命令不适用于新安装。

[原功能记录](https://github.com/ZombieIce/PrajnaTrade/blob/86de436d340a5fa01d1a86ab5e7bce239a87b88c/docs/CAPABILITIES.md#9-如何保持清单与-main-一致)、[调研](https://github.com/ZombieIce/PrajnaTrade/tree/86de436d340a5fa01d1a86ab5e7bce239a87b88c/docs/research)、[验收](https://github.com/ZombieIce/PrajnaTrade/tree/86de436d340a5fa01d1a86ab5e7bce239a87b88c/docs/acceptance)和[架构决策](adr/README.md)供追溯。保留的 [#17 清单与结论](acceptance/issue-17-report.md)及其引用、观察附件和 [#152 对照](acceptance/issue-152-ml4t-backtest-verdict.md)只对原版本有效。

## 9. 如何保持清单与 main 一致

**讨论新需求前**先查本表与当前 main 的差异，再按“用户想完成的操作 → 已有入口与适用数据 → 已验证到哪步 → 最小缺口 → 用户怎样验收”作答。若入口已有，先给可用方法。只讨论会改变用户结果的选择。出现冲突时核对已合入实现和实际验收，标明待核部分并修正文档。

**每次合入 main** 由对应负责人在同一 PR 更新受影响章节与下表。没有用户可见变化也要追加“功能无变化”及核对范围。以 PR 号或唯一变更主题定位，避免要求提交预知自己的 SHA。多次修改同一 PR 只维护一条。合入前独立评审核对入口、限制与证据，合入后由该负责人核对实际树和记录。若直接合入漏记，下一次功能讨论前先补齐。[交付分工](agents/delivery.md#execution-ownership)规定纯文档由总工直接处理，无需 Dot 接单。

只保留可公开的能力和证据索引，不写入私有行情、授权标识、本机路径或私人报告。历史条目记录当时变化，当前使用方式以正文为准。

| 合入索引 | 对功能清单的影响 |
|---|---|
| ETF 未来登记及离线价窗连接复用 | 合成未来登记、延窗及更正金额，停牌与价格同一只读连接且保留独立校验。本地联合工程验收通过；托管 CI 和合入见本批 PR。未验证真实前向或切换现用环境。 |
| 具名 ETF 只读预览、离线公告收录与十对影账 | 具名冻结窗、公告明确零与未知及历史/严格范围隔离、十对共同日比较和显式估值。本地联合工程验收通过；托管 CI 和合入见本批 PR。未验证真实前向或切换现用环境。 |
| ETF 权重、含息试算与具名影账（#438、#416、#418） | 补录合成恢复与容量边界、单次真实历史试算范围，以及严格模式缺证拒绝。未切换现用环境。 |
| 旧栈文档清退 | 功能无变化。核对主线命令、数据契约与技能索引，移除旧操作步骤并保留固定版本和原始证据。 |
| [四模块主线文档同步](https://github.com/ZombieIce/PrajnaTrade/pull/479) | 功能无变化。核对中英文 README、工作区要求、按名研究、架构入口及旧安装边界。 |
| [四模块 P0 单包](https://github.com/ZombieIce/PrajnaTrade/pull/478) | 仓内仅保留 `prajna`。按名运行、查看与显式审计沿用独立账户。因子定义排除未来收益统计，严格双账在同日共同收盘前显示待结。仓外安装、原生隔离及已准开发窗本地复验，不代签托管 CI、发布、现场切换或新数据授权。 |
