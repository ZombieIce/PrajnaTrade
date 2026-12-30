# PrajnaTrade

[English](README.md) | 简体中文

[现用流程与架构目标](docs/architecture/v2-overview.md#scope-and-transition)区分现用系统、独立日线库和四模块设计。

**[先查现有功能与使用边界](docs/CAPABILITIES.md)** · 按研究任务找入口、真实验收范围和剩余缺口。个人 ETF 历史与通用策略包的取数方式分别见清单第 2 节。

**面向个人投资的多策略量化研究与模拟管理平台**

基于 **ML4T + a-stock-data + Prajna Core** 构建——将 Agent 自主研究转化为可验证、可积累的策略与知识资产。只做研究与模拟跟踪，不向券商下单。

## 架构一览

| 核心模块 | 职责定位 | 实现方式 |
| --- | --- | --- |
| **Research Layer** | 市场假设、因子研究、CV 诊断与回测探索 | V2 默认技能；`ml4t-*` 可用于探索 |
| **Shared Data Lake** | 原始证据归档、不可变 Build、Discovery 数据投影 | `a-stock-data` 适配器，观测与权威路径分开存证 |
| **Strategy Packages** | 独立策略资产容器（`manifest.yaml`、代码、配置） | 外部私有工作区 `PrajnaStrategies/` + 仓内合成模板策略 |
| **Research Knowledge Base** | `E0–E4` 假设、实验索引、发现卡片与 Playbook | 仓库外个人知识库；严格执行 `E3/E4` 程序化脱敏回流 |
| **Strategy Manager** | 跨策略数据需求去重与批处理调度 | `src/prajna_core/` 绞杀者模块（Phase 2–4） |
| **Global Shadow** | 跨策略统一模拟净值、持仓与异常只读总览 | 消费 `ShadowResult` 只读投影 → 静态 HTML（Phase 2–4） |

## 三目录物理隔离

1. **`PrajnaTrade/`（公开 Git 仓库）：** 仅存放平台核心（`src/prajna_core/`）、冻结的 V1 引擎（`src/prajnatrade/`）、统一契约、Skills、测试与 1 个纯合成示例策略（`examples/strategies/demo_template/`），不含任何私有策略或个人研究资产。
2. **`PrajnaStrategies/`（外部私有策略工作区）：** 存放真实策略包（通过 `--strategies-root` 指定），验证前冻结 `CandidateDigest`，人工准入后冻结 `StrategyRelease`。
3. **`PrajnaData/`（外部私有数据与研究目录，不进 Git）：** 存放 `market_data/`、`trusted_store/`（Validation 数据与使用记录）、`shadow_ledgers/`、`research_runs/` 与 `knowledge/`。

## 研究与治理主线

固定 70/30 周期示例 · `Discovery（70% Discovery 数据）` → `Validation（30% Validation 数据，隔离执行）` → `人工准入` → `Shadow Live（每版本独立模拟账本）`

- **单次切分（个人 ETF 可选 70/30）：** 每个研究周期只切一次。研究阶段只能读取 Discovery 数据投影；策略代码在受限环境执行。增量更新不重切。
- **本版本的观测路径：** `observed_union` 不证明交易所历史完整或开盘可成交。Validation 记录使用情况，重叠时警告、确认后可继续。策略与基准全期结果可解释且回执有效后，由人决定是否准入该版本，不要求跑赢。历史回放不计入前向业绩。
- **旧版兼容：** 归档省略日期轴仍按 `authority` 解释，其额度规则不变。保留原始字段、回执与计算口径。先[核对工作区版本](docs/workspace-setup.md)，不要据此假定旧版已升级。
- **默认技能：** `prajna-define` → `prajna-data` → `prajna-universe` → `prajna-factor` → `prajna-discovery` → `prajna-validation` → `prajna-shadow`。`prajna-retro` 可选；V1 使用独立入口。
- **恢复[策略探索](.github/skills/prajna-discovery/SKILL.md)：** 在已激活的工作区用 `prajna-discovery runs --strategy etf_daily` 查已完成版本，用 `prajna-discovery progress --batches` 查[中断的扫描及恢复方式](docs/contracts/discovery-scans.md#bounded-scheduling-progress-and-recovery)。
- **A 股核心不变量：** 选用时保留 [ADR 0002](docs/adr/0002-actual-daily-open-execution.md)（`actual-open-v1`）与 [ADR 0003](docs/adr/0003-suspended-holding-carry-forward-valuation.md)（`carry-forward-suspended-v1`）语义；整手下单规则仅限 A 股市场。

### 定义日频策略

按 [prajna-define](.github/skills/prajna-define/SKILL.md#configuration) 预览资产池、生效配置及来源，确认后才创建外部策略包。
通用策略包的新策略默认使用 `observed_union`，自动获取历史；单标的默认买入持有，多标的默认全池月度等权。基准不约束策略代码的调仓时机，起始策略只持现金。
初始资金 100 万元，单边手续费和滑点各 5 bps。逐项采用本次请求、策略、工作区、平台中最先设置的值，显式零费率有效。

### ETF 组合研究预览（P0）

[当前排期](https://github.com/ZombieIce/PrajnaTrade/issues/218)与[已交能力](docs/CAPABILITIES.md)分别维护。命名 ETF 首版跟踪采用[延迟日线 B](docs/contracts/named-real-forward-data.md#delayed-daily-simulation-mode-b)。Data 更新行情，Shadow 记账。合成演练不代表已启用真实来源或账户。

新个人命名数据集用 `etf-history --dataset` 入库、`etf-dataset` 确认切点。已有冻结直接改参，旧研究按原 Grant 复读。
main 已含 #442 的 513500 份额拆分和 #444 的计分子窗、探索含息入口。真实含息验收待补。
个人 ETF 的成员文件布局已用合成旧档验证，原入库请求命中完整旧版本时零下载整理，固定版本离线复读仍只读。
旧逐日分区保留。本机受支持的安装自动配套列布局组件。已有命名冻结可离线整理，组合研究直接复用，无需用户编译、重新下载、登记或切分。本候选的个人 ETF 新入库按标的、不可变内容各存一份日线与状态文件，沿用原始证据和签收。仅在隔离合成环境核验。历史耗时不代表候选性能。

进入[固定版本的研究工作区](docs/workspace-setup.md)，用 `prajna-setup verify --require-isolation`
核对环境。从 [Discovery 的组合流程](.github/skills/prajna-discovery/SKILL.md#etf-portfolio-preview)
开始，使用 `prajna-discovery etf --help`。与上面的通用初始包不同：组合预览默认 100 万元，
单边佣金万一、最低零，滑点万二，印花税零。未复权价格代理不含分红，不代表真实成交。
[#414](https://github.com/ZombieIce/PrajnaTrade/issues/414) 记录新版 M1/M2，工程测试不等于用户验收。

## 历史演进路线（非当前排期）

- **Phase 0：** `src/prajna_core/` 骨架与依赖墙守卫、ML4T 合成对账验收、`a-stock-data` 与 Shadow 评估、知识库开源调研
- **Phase 1：** Batch-1 契约、`a-stock-data` 确定性同步、单次 70/30 隔离切片、外部策略包加载与可信 `E3/E4` 脱敏闸门
- **Phase 2：** 永动机 MVP（新版最小完整闭环）
- **Phase 3：** 股息红利 MVP（税务批次、分红结算、股票 Shadow 行情出口）
- **Phase 4：** 多策略统一调度与 Global Shadow 总览
- **Phase 5–6：** 小市值动态股票池与 Crypto 合约/事件驱动扩展

## 开发与测试

环境要求：Python 3.12+。

```sh
scripts/test.sh fast   # 快速单测与 CLI 套件（跳过 macOS sandbox 隔离测试）
scripts/test.sh full   # 完整测试套件
```

## 文档导航

- **V2 架构总览：** [docs/architecture/v2-overview.md](docs/architecture/v2-overview.md)
- **V2 架构决策：** [ADR 0004](docs/adr/0004-v2-architecture-and-boundaries.md) · [ADR 0005](docs/adr/0005-v2-observed-daily.md) · [冲突索引](docs/adr/README.md)
- **统一契约说明：** [docs/contracts/README.md](docs/contracts/README.md)
- **领域术语表：** [GLOSSARY.md](GLOSSARY.md)
- **编码规范与测试指南：** [CODING_STANDARDS.md](CODING_STANDARDS.md) · [docs/agents/testing.md](docs/agents/testing.md)
- **冻结的 V1 参考：** [Legacy V1 CLI 手册](docs/legacy-v1-cli.md) · [Legacy V1 模块地图](docs/agents/architecture.md)
