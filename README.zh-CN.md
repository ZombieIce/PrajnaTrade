# PrajnaTrade

[English](README.md) | 简体中文

**面向个人投资的多策略量化研究与模拟管理平台**

基于 **ML4T + a-stock-data + Prajna Core** 构建——将 Agent 自主研究转化为可验证、可积累的策略与知识资产。当前仅支持真实行情模拟跟踪，禁用实盘自动下单。

## 架构一览

| 核心模块 | 职责定位 | 实现方式 |
| --- | --- | --- |
| **Research Layer** | 市场假设、因子研究、CV 诊断与回测探索 | 复用原生 `ml4t-*` Skills 与库 + 3 个极简 `prajna-*` Skills |
| **Shared Data Lake** | 原始证据归档、不可变 Parquet 构建、Dev 切片 | 复用 `local_data.py` Parquet 内核 + `a-stock-data` 适配器 |
| **Strategy Packages** | 独立策略资产容器（`manifest.yaml`、代码、配置） | 外部私有工作区 `PrajnaStrategies/` + 仓内合成模板策略 |
| **Research Knowledge Base** | `E0–E4` 假设、实验索引、发现卡片与 Playbook | 仓库外个人知识库；严格执行 `E3/E4` 程序化脱敏回流 |
| **Strategy Manager** | 跨策略数据需求去重与批处理调度 | `src/prajna_core/` 绞杀者模块（Phase 2–4） |
| **Global Shadow** | 跨策略统一模拟净值、持仓与异常只读总览 | 消费 `ShadowResult` 只读投影 → 静态 HTML（Phase 2–4） |

## 三目录物理隔离

1. **`PrajnaTrade/`（公开 Git 仓库）：** 仅存放平台核心（`src/prajna_core/`）、冻结的 V1 引擎（`src/prajnatrade/`）、统一契约、Skills、测试与 1 个纯合成示例策略（`examples/strategies/demo_template/`），不含任何私有策略或个人研究资产。
2. **`PrajnaStrategies/`（外部私有策略工作区）：** 存放真实策略包（通过 `--strategies-root` 指定），验证前冻结 `CandidateDigest`，人工准入后冻结 `StrategyRelease`。
3. **`PrajnaData/`（外部私有数据与研究目录，不进 Git）：** 存放 `market_data/`、`trusted_store/`（30% 尾段与额度账本）、`shadow_ledgers/`、`research_runs/` 与 `knowledge/`。

## 研究与治理主线

`Discovery（70% Development + ML4T）` → `Formal Trailing Validation（30% 尾段，程序级硬隔离）` → `人工准入` → `Shadow Live（每版本独立模拟账本）`

- **单次 70/30 边界：** Discovery 仅可读取独立物化的 Development 视图；Validation 与 Shadow 由可信调度程序运行，策略插件始终在受限身份下加载与执行。
- **A 股核心不变量：** 选用时保留 [ADR 0002](docs/adr/0002-actual-daily-open-execution.md)（`actual-open-v1`）与 [ADR 0003](docs/adr/0003-suspended-holding-carry-forward-valuation.md)（`carry-forward-suspended-v1`）语义；整手下单规则仅限 A 股市场。

### 定义日频策略

按 [prajna-define](.github/skills/prajna-define/SKILL.md#configuration) 预览资产池、生效配置及来源，确认后才创建外部策略包。
新策略默认使用 `observed_union`，自动获取历史；单标的默认买入持有，多标的默认全池月度等权。基准不约束策略代码的调仓时机，起始策略只持现金。
初始资金 100 万元，单边手续费和滑点各 5 bps。逐项采用本次请求、策略、工作区、平台中最先设置的值，显式零费率有效。

## 演进路线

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
- **V2 架构决策：** [ADR 0004](docs/adr/0004-v2-architecture-and-boundaries.md)
- **统一契约说明：** [docs/contracts/README.md](docs/contracts/README.md)
- **领域术语表：** [GLOSSARY.md](GLOSSARY.md)
- **编码规范与测试指南：** [CODING_STANDARDS.md](CODING_STANDARDS.md) · [docs/agents/testing.md](docs/agents/testing.md)
- **冻结的 V1 参考：** [Legacy V1 CLI 手册](docs/legacy-v1-cli.md) · [Legacy V1 模块地图](docs/agents/architecture.md)
