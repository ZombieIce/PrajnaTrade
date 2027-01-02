# PrajnaTrade

[English](README.md) · [工作区准备](docs/workspace-setup.md) · [能力清单](docs/CAPABILITIES.md) · [测试](tests/README.md)

PrajnaTrade 用于在本机研究股票和 ETF。你可以在已获准的历史区间内比较因子、回测策略、查看逐日账户结果，再按需核对输入。

[#478](https://github.com/ZombieIce/PrajnaTrade/pull/478) 合入后，主线只交付 Python 包 `prajna`，命令为 `prajna-discovery`。**正在使用旧安装？** 继续用原环境查看历史报告、处理未结事项和运行定时任务。合入代码不会升级工作区，新包不直接接管旧账。

[ADR 0007](docs/adr/0007-v3-unified-strategy.md) 记录 v3 策略设计。当前使用方式仍以下文为准。

## 先确认环境

在独立的新检出目录中，用 Python 3.12 和 uv 安装锁定依赖并检查命令。

```sh
uv sync --locked --no-editable --python 3.12
. .venv/bin/activate
prajna-discovery --help
```

安装只提供程序。研究还需要本机的 DuckDB 扩展、受信目录、已有研究定义及获准的 Development 数据。执行 ETF 策略包或用固定因子驱动股票策略，还需可用的 macOS 原生隔离。首次使用先看[准备条件和目录说明](docs/workspace-setup.md#single-package-workspace)。已有配置的用户可直接运行。

## 按名运行研究

以下示例中的变量是已配置的绝对路径。每次选一个工作区和独立的账户目录。`three` 和 `history-a` 代表已登记的研究名，安装包不含这些数据。

```sh
# 股票
prajna-discovery --root "$STOCK_ACCOUNT" run three --stock-workspace "$STOCK"

# ETF 组合
prajna-discovery --root "$ETF_ACCOUNT" run history-a --etf-workspace "$ETF"
```

保留同一账户、研究名、工作区和研究参数，按目的替换操作名。

| 目的 | 操作 | 结果 |
|---|---|---|
| 新算或续算 | `run` | 处理所需预热与研究区间，保存账户结果 |
| 查看已存结果 | `show` | 核对当前范围和绑定，普通查看不重算、不读行情正文 |
| 核对已存输入 | `audit` | 复核账链和输入，返回已核阶段、快照及交易日数 |

比较因子另用 `compare`。缩池、换窗和改参见[操作说明](docs/workspace-setup.md#named-research)。已有覆盖内复用入库版本，无需手工制包。

## 四模块的分工

| 模块 | 负责什么 |
|---|---|
| [Data](src/prajna/data/) | 接收已获准的本地材料，核对、版本化，按范围提供行情和事件 |
| [Factor](src/prajna/factor.py) | 按决策时点可见的数据计算因子，分开研究统计和策略输入 |
| [Engine](src/prajna/engine.py) | 逐日处理成交、费用、持仓、分红及折算，各账户独立记账 |
| [App](src/prajna/app.py) | 提供命令、记录开发暴露与验证用样、组织报告与跟踪 |

已用真实历史开发窗口验证股票与 ETF 回测。原价收益不代表含息收益。**正式验证、双账跟踪和网页看板尚未完成现场接管**，相关流程目前只做了合成验收。详见[版本与切换边界](docs/architecture/v2-overview.md#scope-and-transition)。
