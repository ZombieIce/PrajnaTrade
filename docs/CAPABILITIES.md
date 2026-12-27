# PrajnaTrade 现有功能与使用边界

本文回答三个问题：**现在能做什么？从哪个入口开始？要完成新的研究还差哪一步？** 以已合入 main 的实现为准。研究工作区可能固定在旧版，先用 `prajna-setup verify` 核对安装版本。

首轮盘点基线为 [affe51b0](https://github.com/ZombieIce/PrajnaTrade/commit/affe51b01362fcd1aee7c00e4b8a36ab234b6aaf)（2026-12-17）。文末按合入记录维护。这里只记录产品能力与证据边界。ETF 稳定版见 [#414](https://github.com/ZombieIce/PrajnaTrade/issues/414)，[#218](https://github.com/ZombieIce/PrajnaTrade/issues/218) 保留历史结论，命令细节见各节链接。本清单不授予取数、验证、账户或发布权限。

[当前排期 #218](https://github.com/ZombieIce/PrajnaTrade/issues/218) · [共用数据读取设计](architecture/v2-overview.md#named-etf-data-reuse) · [交付分工 #350](https://github.com/ZombieIce/PrajnaTrade/issues/350)。下文的产品阶段、旧批次和证据编号仅用于识别适用范围。

[Prajna Data 定稿](https://github.com/ZombieIce/PrajnaTrade/issues/414#prajna-data-架构精简定稿) 与 [#430](https://github.com/ZombieIce/PrajnaTrade/issues/430) 描述目标。下文仍按已发布入口区分适用范围。可选预览、普通报告快读与授权精简以对应实现和验收为准。

## 1. 从研究问题选入口

| 我想做什么 | 先用什么 | 当前能走到哪一步 |
|---|---|---|
| 从空工作区取得 511260、513300、518880，之后离线重用 | [PrajnaData 三 ETF 历史](contracts/etf-history.md) | **真实用过**。私有存储、差集更新、固定版本复读、研究切分 |
| 拿另一只 ETF 的一段日线 | [Minimal ETF](contracts/minimal-etf.md) | **已有入口**。可选支持的代码和日期，单次 1–16 只、至多 366 个自然日。单次获取不代表已打通后续策略研究 |
| 保存多个策略共用的标的集合 | [Universe](contracts/universe.md) | **已有入口**。定义、定版、绑定、按日导出。简单策略可直接声明代码，无需另建资产池系统 |
| 用同一份真实行情比较四档阈值和月度等权 | [三 ETF 策略示例](../examples/threshold/README.md) | **真实用过**。可查看净值、交易和失败原因，可跨会话恢复 |
| 看单只 ETF 的动量与未来收益关系 | [单 ETF 因子研究](contracts/factor-fixed.md#standalone-etf-momentum-393) | **真实用过**。511260 完成基础统计和诊断复验，无需先建策略包 |
| 编写自己的 Python 策略、扫描参数 | [Define](../.github/skills/prajna-define/SKILL.md) 和 [Discovery](../.github/skills/prajna-discovery/SKILL.md) | **已有入口**。可在兼容的策略包与数据路径上研究；旧 `etf-thresholds` 只接指定策略 |
| 用获准 ETF 研究永久组合或全天候 | [组合预览](../.github/skills/prajna-discovery/SKILL.md#etf-portfolio-preview) | **P0 工程入口**。真实篮子、联网与 M1 用户体验分列待验，见第 5 节 |
| 将研究结果送去样本外验证和模拟跟踪 | [Validation](../.github/skills/prajna-validation/SKILL.md) 和 [Shadow](../.github/skills/prajna-shadow/SKILL.md) | **有条件**。已有受控流程，个人三 ETF 的 L3 探索报告不能直接转正式候选 |
| 研究历史主板小市值 | [历史目录](contracts/historical-directory.md)、[股本](contracts/capital.md)、Universe | **分段实现**。完整历史、多日截面及真实策略闭环仍待验 |

“真实用过”只覆盖所列输入和操作。“已有入口”说明能找到实现或明确契约，不能推断所有数据源、资产和运行模式都已实测。合成演练只能证明相应工程行为。未合入的 PR 不计入当前功能。

## 2. 三条数据路径怎么选

**最容易混淆的是选了代码、取得行情、获准让策略读取行情这三步。** 它们由不同入口完成。先确认使用哪条路径，再谈扩展。

### 2.1 个人 ETF 历史与原三 ETF 实测范围

新个人命名数据集用 `etf-history --dataset` 入库、`etf-dataset` 确认切点。已有冻结直接改参，旧研究按原 Grant 复读。 #457 在原归档、当前许可和同一保护日历内，可用[独立历史预览和确认](contracts/etf-history.md#independent-history-within-one-original-frozen-archive) 为新篮子选独立连续预热起点，确认来源后沿用原命名切点入口；旧冻结与普通缩池规则不变。
main 已含 #442 的 513500 份额拆分和 #444 的计分子窗、探索含息入口。真实含息验收待补。
独立合成入库已验证无逐日行情副本的跨日列块、旧版混合增量、固定复读、备份恢复与中断续写。pip 和 uv 从主包使用同一[固定摘要的原生组件](../native/layout430/README.md)，默认仍双写。Darwin arm64 的 CPython 3.12 安装固定 PyArrow 26.0.1，其预编译轮子最低为 macOS 12。原生写入仍要求 Darwin 25 及以上，其他平台安装不比较内核版本。

固定十二只合成配方可在隔离工程环境对照逐日布局和跨日连续列块。物理索引和签收身份不同，不能互换冻结。个人研究入口不变。

个人 ETF 的成员文件布局已用合成旧档验证，原入库请求命中完整旧版本时零下载整理，固定版本离线复读仍只读。
逐日分区继续保留。升级时可用 [etf-history 命名离线整理](contracts/etf-history.md#offline-organization-of-one-existing-named-freeze)，仅整理原冻结预热及计分范围，组合预览和执行通过 data_layout 标明实际布局。已承诺的连续列布局缺引用时拒绝读取，只能由离线整理入口核对恢复。历史耗时不代表候选性能。
工程专用长窗分支另按固定配方核对 12 只 60 片、13 只 3 片、4 只 5 片的合成覆盖，不提供外部清单入口。
内置 `personal-etf-thirteen-v1` 合成配方在新签收时发布成员文件。旧签收须已有同版本布局绑定且原覆盖证据完整，才能在原冻结内使用成员接口。

默认代码为 511260、513300、518880。P0 可用 `--symbols` 明确选择 1–16 个受支持的沪深 ETF，首验目标 3–10 只；这不是对任意代码、历史覆盖或留存的保证。可以在已安装对应版本的外部工作区先做只读预览。以下日期只作示例。

```sh
prajna-setup verify
prajna-data etf-history --start 2020-01-01 --end 2025-12-31 --preview
```

1. **获取与复用。** 安装可选 `source` 依赖。按个人使用与归档许可执行。使用 BaoStock 日线，查询截至上海昨日。先确认目录和上市信息，按标的、日期分片。相同授权下复用已核实的分片，延长区间只补缺口；中断后重复原请求可继续。用 `--offline --version` 精确复读。参见 [入口实现](../src/prajna_core/data/etf_history.py)。
2. **质量与时点。** 保留未复权价格、单位、缺报、零成交和隔离原因。获准私存的原生 BaoStock 未复权 ETF 日线按来源和单位判定，不按代码放行；整元成交额超出价量两界不超过 0.50 元时保留原值并提示，区间内的小数成交额正常保留；真实冲突及占位价不能冒充有效成交。经济生效、历史可见证据、实际收件和可查询时间分开。精确证据、可信同期上界和 L3 探索假设需要区分。今天下载不能证明当日系统已收到。
3. **旧 Grant 路径的授权与切分。** 从同一发布版本经 `authorize-etf-research` → `build-daily --cycle-reference` → `cycle-daily` → `project-daily`。Build 固定读哪些版本、字段和区间，周期固定共同起点、预热及一次 70/30 切分。按交易日取前 70% 向下取整为 Discovery，其余为 Validation。各策略不因参数变化重新切分，后续缺口仍留在日历上。研究代码只得到允许的投影。[Build 契约](contracts/daily-build.md) · [周期契约](contracts/daily-cycle.md)
4. **使用和撤权。** 新许可按明确期限签发；只有来源明确允许的个人归档探索研究才可显式选择持续到撤销，来源限制仍生效。 审阅、研究、拟合权限分开。读取和缓存复用都核对现权。可用 `revoke-etf-research` 撤销。升级后旧授权不继承，只有可核验的历史链能跨代撤销。重叠计数只计可证明属于同一物理工作区的历史；链不完整时显示未知，不能据此宣称样本独立。[撤权](https://github.com/ZombieIce/PrajnaTrade/pull/409) · [重叠披露](https://github.com/ZombieIce/PrajnaTrade/pull/410)

证明范围见 [真实获取与更新](https://github.com/ZombieIce/PrajnaTrade/issues/391)、[首次体验](https://github.com/ZombieIce/PrajnaTrade/issues/247)。原有真实迁移证据只覆盖精度修正前版本；后继版本的部分故障恢复由合成样例验证。

### 2.2 按需取数、导入和管理数据包

以下都是 `prajna-data` 的操作入口。在私有数据根操作，不将原始数据或回执带入公开仓库。

| 任务 | 子命令 | 可复用能力及限制 |
|---|---|---|
| 选代码取日线 | [minimal-etf](contracts/minimal-etf.md)、[acquire-daily](contracts/acquire-daily.md) | 预览预算、来源和窗口，执行与归档分权。无留存的传输没有可复读版本；主板与 ETF 的来源范围分别核对 |
| 本地导入与初始化 | [import-daily](contracts/daily-import.md)、[init-packs](contracts/init-packs.md) | 已有带校验的本地包导入、指定窗口、分片及发布路径。部分包需要外部清单或获许可原件，不能承诺自动补全所有 Standard / Full 字段 |
| 版本及字段核查 | `version`、[diagnose](contracts/field-diagnostics.md)、`calendar` | 复核固定版本、字段证据、缺口及原因。日历样例预览不提供完整交易所日历 |
| 更新与调度 | [update-packs、update-jobs](contracts/update-packs.md) | 补窗、检查订阅、取消与显式唤醒。具备任务接口不代表已部署后台定时服务 |
| 修订与恢复 | [revision-impact、recalculate-daily](contracts/daily-revisions.md)、[storage](contracts/daily-storage.md) | 查看受影响的引用和周期、比较修订、空间核查、备份恢复。更新发布新版本，旧引用不漂移。恢复市场数据不等于恢复读取授权 |

### 2.3 通用策略包的观测日线

普通日频 ETF 策略包默认使用 `observed_union`。按包声明通过 `plan`、`sync` 等获取兼容历史，`progress`、`cancel`、`--resume` 处理任务，`receipt`、`rebuild` 支持按归档复现。兼容请求可共享已验证来源窗口。腾讯价格与新浪因子等观测证据各有口径，观测日期并集不能证明交易所全历史完整或开盘可成交。[采集回执](contracts/observed-acquisition.md) · [观测日历](adr/0005-v2-observed-daily.md)

个人 `etf-history` 与这条路径并存。不能拿通用扫描回执代替专用报告，也不能拿专用版本 ID 直接当作通用策略的周期授权。新日历消费者遵守 [ADR 0006](adr/0006-v2-calendar-migration.md)。

## 3. Universe 与主板研究

[Universe 使用指南](../.github/skills/prajna-universe/SKILL.md)支持独立定义股票池和 ETF 池，不要求先编写策略。以下功能要区分定义、历史证据与当期可用成员。

- `create`、`version`：指定代码、主板、ETF、组合市场、带筛选市场、历史导入及集合操作，保存精确定义版本。
- `bind`、`export`：绑定匹配且已授权的 Build 与周期，按日导出 Discovery 成员。跨策略复用同一定义时权限单独检查。
- [analyze](contracts/universe-analysis.md)、`assess`、[plan](contracts/universe-plan.md)：成员变动、范围比较、覆盖损耗、筛选和排名、按调仓日形成目标与处置原因。缺少关键证据导致排名受阻和真实空集是不同结果。目标不是成交记录。
- 现有 [directory](contracts/historical-directory.md) 与 [membership](contracts/membership.md) 处理历史身份、风险状态、指数与行业快照。可显式设置仅排 ST、停牌，避免带入默认上市天数等额外筛选。
- [capital](contracts/capital.md)、[financials](contracts/financials.md)、[indicators](contracts/indicators.md)、[actions-daily](contracts/daily-actions.md) 提供时点股本与市值、报告口径、指标依赖、除权除息解释。功能依赖可用原件及版本，不能把当前快照倒推为历史时点。

**仍需核实**：完整历史成员含退市、股本事件及可用时点、多日面板、真实筛选至回测的连续交接。样例或单日结果不能证明多年小市值策略可复现。[数据覆盖 #397](https://github.com/ZombieIce/PrajnaTrade/issues/397) · [历史选股 #398](https://github.com/ZombieIce/PrajnaTrade/issues/398)

## 4. 定义、运行和迭代策略

### 通用策略包

1. [Define](../.github/skills/prajna-define/SKILL.md) 预览日频研究的代码、资金、费用、滑点、数据和基准，确认后再创建。默认初始资金 100 万，单边费用和滑点各 5 bps。单标的默认买入持有，多标的默认月度等权。起始策略持现金，基准不会替策略建仓。
2. 策略作者可在已登记的 Python 策略包中实现决策。框架提供获准历史、持仓和执行反馈，策略输出目标权重（含 CASH）或维持原状。平台处理交易单位、资金约束、成交与未完成订单。策略代码、参数和依赖随研究记录固定，数值计算受[策略计算边界](contracts/strategy-compute.md)约束。
3. [Discovery](../.github/skills/prajna-discovery/SKILL.md) 按策略名、变体和研究周期组织结果。`run --variant` 跑单个版本，`run --grid … --preview` 先看扫描规模。`runs` 查历史，`progress --batches` 和 `progress --batch` 找未完任务并按原批次续跑。见[扫描契约](contracts/discovery-scans.md)。
4. 已有开发快照脚本和 A 股回放入口。回放可按对应模式处理停牌估值、现金分红权益与到账、股份变化等事件。数据包、时钟和交易规则要逐项匹配，不能把事件处理能力直接算进普通 ETF 价格收益。

### 验收过的固定三 ETF 研究

[阈值示例](../examples/threshold/README.md)与 `prajna-discovery etf-thresholds` 提供可重复的比较。真实 L3 路径使用 `--l3-price-replay`。三只 ETF 初始等权，任一标的相对建仓或上一次**完成**再平衡时的参考价，涨跌幅绝对值严格超过阈值，就对全组合再平衡。部分完成不重置锚点。

- 同一冻结研究区间比较 5%、10%、15%、20% 四档与月度等权。可以执行、恢复、查看本机明细并导出受限摘要。
- 上海交易日 D 的 15:31 决策，下一交易日未复权开盘价作记账代理，按 100 份整手约束处理。缺价和占位值不能冒充成交。开盘状态未知时不能据日末状态证明开盘可交易。
- 真实体验覆盖 1,038 个 Development 交易日。该天数属于当次固定样本。报告反映价格代理模拟，不证明当时报价可得、实际成交或含分红总回报。见 [#392](https://github.com/ZombieIce/PrajnaTrade/issues/392) 和 [#297](https://github.com/ZombieIce/PrajnaTrade/issues/297)。

## 5. ETF 组合研究预览（P0）

在[固定安装版](workspace-setup.md)核对工作区和隔离。按照[组合流程](../.github/skills/prajna-discovery/SKILL.md#etf-portfolio-preview)衔接数据、Universe 或指定代码、策略包与 Discovery。**默认未复权价格收益不含分红，不代表总收益；开盘价只是假设成交代理。**

| 操作 | 入口与边界 |
|---|---|
| 新会话找回 ETF 研究 | `prajna-setup locate-etf` 限于已登记工作区、匹配的已装版本和明确的本地范围；唯一匹配按 `resume_argv` 复读，多解提示选择。原回执核对代码、参数、权重（含零权重和 CASH）、成本、版本与冻结周期；旧版逐份用 `resume --run`，缺证即停，CSV 不作身份依据。 |
| 接着原研究做 | 直接用 `etf preview`；唯一匹配时自动找当前许可、固定版本与已证明的原切分。有歧义时按标的或研究名称区分。同一私有工作区能独立核对原许可、Build 和原切分时，不因旧升级记录缺环要求重签，重叠总数标记未知。原许可自然到期后只证明边界，读取必须另有同范围现权；撤销、来源失效或原切分缺证均不重切 |
| 看覆盖和研究口径 | `prajna-discovery etf preview` 在已有研究许可内只读核对每只 ETF 覆盖、共同日期、预热、成本、代码及基准。新增标的需另有许可；`--inherit-cycle` 只核对原留出边界，不能继承权限 |
| 旧 Grant 路径查看首次切分备选 | 首次独立周期可用 `prajna-discovery etf preview` 三选一：`--discovery-end`、`--holdout-years`、`--discovery-percent`。只输出获准的 Discovery 窗口与覆盖摘要；留出重叠未核验，不列尾段。不签发可运行的 `preview_id`，不冻结、不执行，不以默认 70/30 替代。续研沿用原切点；原 70/30 运行入口不变。见[切分指引](../.github/skills/prajna-discovery/etf-split-guidance.md) |
| 旧 Grant 路径确认首次自定义切分 | 另走 `prajna-discovery etf freeze-cut`：在已有有效授权内，用相同的三选一选项做只读预检。用户核对实际 Discovery 日期、篮子、固定版本和范围后，原样提交，另加本动作的 `--preview-id`。复用完全匹配的正式 Build；只确认新增周期，不运行策略。之后普通 `etf preview` 与 `etf run` 仍独立。旧切点、原授权与留出门禁不变，失败不回退或扩大范围 |
| 建包或改策略 | 首次任选固定权重、永久组合、全天候分组、逆波动、基础 ERC；再用外部 Python 包。权重严格越界才调仓与旧价格涨跌阈值不是同一规则。零息 CASH 不等同于短债或货币 ETF |
| 运行 | `etf run` 校验预览后自动准备或复用冻结周期。初始 100 万、单边佣金万一最低零、滑点万二、零印花税；资金、佣金和滑点以生效配置为准。多资产月度等权、单资产买持，另列买持对照，明示是否含 CASH |
| 停牌与份额折算 | 预览按日列出停牌和缺证。已证实的全天停牌仅在有可靠前价且事件可解释时延续估值，不生成行情或成交。按内置已核实公告处理拆并，并非全市场事件库；异常跳价运行时提示，不推断折算 |
| 风险和缺口 | 逐账户查估值标记、折算和信号依赖。按原日历统计风险窗口有效报价和连续停牌；缺证或样本不足的受影响结果不能当成完整比较 |
| 比较、恢复 | `etf compare` 仅读取同周期、同计分区间、同成本、同对照及同估值和事件口径的命名试验，列出收益差和失败。用 `etf resume` 在现权内查回原净值、回撤、波动、订单和成交，不运行当前 Python、不重切、不覆盖历史结果 |
| 参数稳健性对比 | `etf compare --robustness` 用同一批合规回执展示按年分组、月末采样的滚动收益和参数表，可用原 JSON 或本机 HTML，保留失败与本次未观察项；不能证明策略进程计算环境一致时不归因参数差。不执行策略、不选择优胜者；合成回归，不代替真实 M2。 |

**513500 份额拆分（#415 修复候选，待验）。** [博时基金 2022-03-18 事前公告](https://www.sse.com.cn/disclosure/fund/announcement/c/new/2022-03-18/513500_20220318_1_ZwC16pmA.pdf)是当时可知的事件依据：2022-03-28 为权益登记日，2022-03-29 停牌并变更登记，每旧 1 份转为新 2 份。[2022-03-30 结果公告](https://www.sse.com.cn/disclosure/fund/announcement/c/new/2022-03-30/513500_20220330_2_VODYJTry.pdf)事后核实变更登记并明确当日起复牌，不作为 03-29 或更早的决策输入，也不是实际成交证据。

候选沿用既有份额事件处理，用整数倍率 2 折算登记持仓；这不产生交易或收益。合成对照的预期：登记日 100 份、未复权前收 `P`，停牌日变为 200 份、参考估值价 `P/2`，持仓价值仍为 `100P`。原始开收盘留空，不撮合、不收交易费。复牌按真实未复权报价恢复估值；若隔离样例的复牌价为 `Q`，期间无交易且不计分红，持有收益应为 `2Q/P−1`，不强行抹平波动或从价格跳变反推事件。策略与两对照的执行、缓存/复读及 512100 回归仍以独立工程证据为准；公告核对不是安装版、真实本机、CI 或 M1 新验收。

**个人探索含息（#416，由 #444 合入）。** `prajna-data etf-income` 可准备已证实区间的版本，`etf preview/run --dividends research --income-version …` 在现有授权内离线使用。区分实际事件、已核实零分红和缺证，个人研究不等于严格 reviewed。新浪基金分红历史与后复权因子是同源核对；在线未留原件只供诊断、不得用于含息；已留存的定期报告和必要的实施公告由操作人核实，本工具不声称自动审阅 PDF。任何标的证据不足时全组合只算价格。见[准备与验收边界](research/etf-research-income.md)。未做新真实采集、六 ETF 实测、正式验证或 M2 验收。

**可选现金分红研究。** 场内公告的登记、除息和红利发放日期仅接受本次分红方案后能完整识别的确定日期栏（已支持的登记、除息、发放、划拨/清算/结算栏）；未知栏目/残留和无法区分的场所标签不认定事件；金额和份额单位必须来自完整方案栏的明确正数和单一单位；V2 公告归档遇缺失或零金额时拒绝覆盖证明，不据此认定已核实零分红；旧 V1 沪深采集遇已识别的现金分红公告无法解析时同样中止本次同步，保留既有版本，不将此公告解释为无事件；这不扩展旧来源权限或其他覆盖规则。不以后一栏的日期补前一栏，只有场外发放日、场内日期不唯一或只给出备选日期/日期范围时不认定本次现金事件。 在组合的 `etf preview` 和 `etf run` 使用相同的 `--dividends reviewed`。复用[已核对的交易所公告枚举](research/real-etf-data-sources.md#4-corporate-actions)，不下载行情。仅当所有标的及全可见区间均有证明、估值完整时，按登记日收盘份额和场内到账日计算含现金分红的总收益。缺覆盖只做价格研究，已核实权益单列但不注入资金。价格收益在含息账户中为同一组实际模拟成交扣除累计分红的贡献，并非重跑不分红策略。历史默认报告仍按原口径恢复，不与新口径混排。流水、风险输入、非可用应收和到账日收盘的转换见[合成金样](../tests/test_v2_etf_income.py)。本批未执行真实研究、未验收 M2，亦不代表单独支持任意货币 ETF 收益分配方式。

**组合数据投影（工程优化）。** 已核对的同次 Discovery 分区头只复用内存中的元数据；每个行情分区仍在读取前重新核验当前许可、截止时间和原始内容。现有策略、冻结切分、含息与价格口径以及回执格式不变。见[性能与边界证据](research/etf-discovery-projection-performance.md)。

[合成回归](../tests/test_v2_etf_research.py)仅验证工程机制。新增组合真实本地使用、许可内补数、同口径五 ETF 对照和 M1 用户结论见 [#414](https://github.com/ZombieIce/PrajnaTrade/issues/414) 与 [#415](https://github.com/ZombieIce/PrajnaTrade/issues/415)，未有对应记录前均待验。不可用 #247/#297 原案例推定 M1 通过，或据此进入正式验证及模拟账户。

M1③ 的安装定位、回执复读和外部 Python 策略已做**合成工程验证**：已准备的离线依赖环境可通过正式 Discovery 入口执行示例策略并恢复同一回执。冷准备诊断曾触及现有超时，未作为通过或新增 CI 门槛。真实五 ETF 原研究的恢复、运行和 M1③ 人工验收仍待办；本阶段不读取 Validation。

### 本机 ETF 组合续接（#438）

- 已明确的长期个人 Discovery 偏好可按相同所有者、来源和权利自动登记新本机版本。数据下载不等于研究授权；过期、撤销和范围变化不会被静默绕过。
- 归档保持原物理分片，逻辑日期范围可早于原分片结束日。若连数据操作端都不可读分片尾段，用 [仅元数据的日期视图](contracts/etf-history.md) 复用先前完整核验的原发布；发布不读行情，获准逐日数据由继承原冻结切分的 Discovery 首读核验。获取时只补真实缺口。
- 在同一工作区以 `--symbols` 选组合；需要指定前序研究时用 `--from-study` 和研究名。核对祖先和冻结边界，只计算已开放且当前许可及覆盖内的日期。旧升级曾缺摘要时，可用同一物理工作区的原授权和冻结证据核验该切分，留出区重叠仍显示未知。可见预热、计分区间及缩短理由。
- `prajna-discovery etf compare --study-run STUDY/RUN --study-run STUDY/RUN` 对齐适用的同源已保存试验的共同计分日期，并显示各自固定数据版本、原计分区间、可核实的预热、缩短原因和各自原基准。费用、收益口径或估值证据不能对齐时拒绝。可选 `--format html`。这是已有策略和对照的净值比较，不另建共同基准，不做单资产分散贡献归因。
- 切分备选和比较显示不改写任何旧行情、研究、回执、冻结或模式，不改变来源许可、撤销、归属、留出或正式 Validation/Shadow 门禁。未引入实验性工作区偏好。工程证据仅合成；原十三 ETF B2 体验记录保留，不代替本轮真实恢复或 M1 人验。

### 全新本机个人数据集（#438）

**个人研究 · 命名价格回测（#430）** 沿用预览、运行和复读。入库核对行情、时点和版本。整窗和指定计分子窗分别核验本次选择及停牌。独立历史在同一直接父版本下复用覆盖所选成员、字段的已提交列。若起点更早，只为缺少列覆盖的早期日期读取原受限分区或成员文件。损坏仍阻断读取。每次预览和运行独立核权，三账共享本次投影，各自计算。符合条件的内存决策逐次核验控制记录、撤销和期限。旧回执、含息、正式验证和 Shadow 入口不变。入库保留完整字段签收。每次核验同一份签收时只计算一次完整字段契约摘要，重新核对来源、原始单元、时点和现权。已对照独立篮子长窗的列读取与三账。摘要去重仅做合成短验，长窗 30 秒目标未验收。

- 本地候选支持冻结父篮离线缩池时逐片区分归档格式。旧片须保留逐日原件，单写片按父版索引核对所选标的在原预热和计分日的获准字段与时点。子集只保存引用，不下载、不复制、不另切分。仅用合成归档核验。

- 若只研究冻结 Development 的一段，在命名数据集的 `etf preview` 和 `run` 同时传 `--score-start`、`--score-end`（含两端，须为本篮已冻结交易日）。沿用预热长度，候选和两基准从初始现金、零持仓重新起算；不继承旧仓、不重切、不打开留出区。这是独立试验，和对齐旧回执净值不同。未指定日期仍是原全窗。需含息时按[子窗证据规则](research/etf-research-income.md)使用从实际预热首日至计分末日的版本；登记时未持有，不因派息落在计分窗而取得现金。

- 命名数据集的跨篮子比较用 `prajna-discovery etf compare --dataset-run 数据集甲/monthly --dataset-run 数据集乙/monthly --format html`（试验名使用登记时的英文标识，例如 `monthly`）。每个数据集独立复核当前权限，必须共享原冻结边界，候选在回执中记录的生效调仓频率必须一致；试验名不能代替频率证据。只比较已保存的共同窗口净值，不重跑、不重置持仓、不读取验证行情。
- 在独立新建的受管工作区，先核对私有来源和历史覆盖，再用 `prajna-data etf-history --execute --personal-research --dataset NAME` 登记获准的来源版本；不读旧工作区、不创建逐研究 Grant。
- 正式安装同时登记锁定的 ML4T 与来源依赖（BaoStock 0.9.4）；只安装客户端并不取数。旧环境不自动更改，依赖校验不放宽。
- 正式取数中止时显示已归档/待补分窗、暂停标记及已证实的失败阶段；缺少脱敏证据时不猜来源错误。先零请求重算差集，不自动扩大请求或重试。
- 在同一物理工作区及数据根内，显式升级后可沿完整可验证的安装代际链续接原命名数据集和已归档分窗；不改原身份、来源凭据、撤回或冻结。代际证据缺失、换根或许可失效仍拒绝。
- 新升级代的锁定 Python 运行时与受保护的安装元数据分开；保留旧代路径和回执，不放宽来源进程的隔离检查。
- 用 `prajna-data etf-dataset --name NAME` 加所选切分参数预览，经用户核对后用本次 `--confirm PREVIEW_ID` 冻结。之后以 `prajna-discovery etf preview|run|resume|compare --dataset NAME` 选择该数据集，可用 `--dataset-version` 固定版本。策略运行使用独立的策略预览 ID；既有工作区仍走原入口。
- [数据集契约与中断边界](contracts/etf-personal-dataset.md)：明确撤回来源后停止访问；撤回或冻结记录若状态不完整，停止且不重新登记、重刻或自行重建记录。另一已登记篮子可显式继承同一保护边界；需核验共同标的原分窗、各篮子独立授权、相同固定截止及完整留出交易日。各篮子单独冻结和复读，不新增研究周期、不给未注册资产授权。
- 本机正式入口已完成十三只与十二只 ETF 的真实数据技术实测：共用冻结边界，月度与季度等权四次 Discovery，跨会话复读，并按同一频率比较共同窗口。结果为价格收益；未运行正式 Validation。此处不发布私人回执或业绩，也不代替用户验收、合并许可或主线 CI。

命名历史入口可在一次串行执行中复用同来源、同区间的日历及同标的完整目录，只查缺失行情窗口，保留原版本证据。合成取证单列，不代表真实源耗时或上线验证。

### 本机 ETF 研究报告（P1）

[本机报告](contracts/etf-operator-report.md)把已有命名回执或同口径比较另呈为离线 HTML。
输出沿用原权限、数据版本、计分区间、费用及失败状态，不启动新研究、不重新切分。
同口径单策略和多策略可在中文 HTML 勾选净值/回撤，核对共同计分区间、分年收益、费用、期末份额及模拟成交。每份命名回执只复读一次，不重新取行情或运行策略；可按需展示原参数稳健性，缺失不填零。
已做安装版合成验证，真实报告数值复核与 M2 体验另验。

## 6. 因子研究

[因子入口](../.github/skills/prajna-factor/SKILL.md)区分定义、计算和拟合。各层的适用范围不同。

- [登记与版本](contracts/factor-registry.md)支持内置、工作区、策略范围的定义、别名、依赖及生命周期管理。`start` 固定定义和依赖，单靠这个动作不会生成收益报告。
- [表达式](contracts/factor-expression.md)、[受限 Python](contracts/python-factor.md) 和[多输入对齐](contracts/factor-alignment.md)提供计算基础。已有[收益、动量与反转](contracts/factor-returns.md)、[趋势与突破](contracts/factor-trend.md)、[量价等市场算子](contracts/factor-market.md)，以及波动、下行风险、截面排名和标准化等能力。算子或合成样本通过不代表真实行情已提供所需字段。
- [固定投影首算](contracts/factor-fixed.md)经 `authorize-fixed`、`evaluate-fixed` 使用获准的决策数据。[标签](contracts/factor-labels.md)另核拟合权限、期限、交易状态、价格、基准和成熟时点。决策权限不自动包含拟合，未来结果不回填历史信号。缺少执行证据时保留缺口。
- **独立单 ETF 研究已可用**。[#412](https://github.com/ZombieIce/PrajnaTrade/pull/412) 允许不建策略包，按 `start --scope builtin --factor etf_momentum`、`authorize-etf-fit`、`study-etf`、`study-etf --verify` 使用固定版本。诊断版另选 `--diagnostics` 并核对相应授权。完整参数见[操作契约](contracts/factor-fixed.md#standalone-etf-momentum-393)。

已在 511260 冻结 Development 上离线完成 20 日动量研究与复验。1、5、20 日未来收盘窗口报告给出配对数、重叠、正与非正动量分组、择时（空仓收益按零）和恒持对照。诊断含 Pearson、平均秩 Spearman、60 日滚动统计、非重叠样本与移动块抽样区间。解释时保留窗口重叠与截断影响。

单 ETF #393 可另固定相同窗口的内置 `etf_trend`，在动量授权时选择 `--compare-study`，通过原报告入口输出共同成熟日期、方向分歧、各自择时与恒持平均，以及同版复验。只有收盘价和停牌状态，不扩权限。真实本地首例与工程测试独立保留；不代表正式用户体验。

单 ETF #393 在同一原单 ETF 因子入口加入收盘突破和预先固定阈值的日收益波动率。突破按连续已知假转真、最短间隔去重，分列成熟事件和普通真假状态，共用同期无条件对照；波动率同样本按固定阈值分组。仍仅读收盘价和停牌状态；量价须有独立成交量字段权限，已有合成不代表真实可用。真实本地研究与正式用户体验分开。

单 ETF #393 使用原已存日线的同一认证分区，为真实量价研究按需补读 `etf_volume`（份）。沿用原冻结价格授权与既有窄研究字段授权，双权均当前才读；保持旧三字段证据、版本和切分，不重发数据，不让原价格研究多读量。量价报告包含实际逐日覆盖、首个完整窗口独立算术及同版复验。仍为私人历史原价研究；成交量可用性按现有独立权限核对。

这是单标的时间序列诊断。它不提供账户净值、开盘可成交证明或股票截面 ICIR。更多因子族、真实成交量补证、跨资产截面报告与全套增量缓存应分别按已合入证据更新。

- **多 ETF 独立描述性对照（#394）**：固定同一原开发期和当前窄授权，按每因子每期限精确交集比较所选 ETF；共享读取、私有结果复读和收藏/人工评价。参见[契约](contracts/factor-fixed.md#multi-etf-descriptive-cohorts-394)。只给原价描述性诊断，不建立账户业绩或实盘资格。旧单标的报告保持独立。
- **通用因子框架及看板入口（#394）**：`research-etf-multi` 在现有有效窄权限内选标的、评分窗口和参数，按需读取预热及评分字段，显式保存共同配对；可组合已有原价收盘表达式。运行 `etf-multi-board --open-browser`，单数据组直接打开，多组按名称、成员、区间、版本、冻结、Build 和开发快照选择；从收藏点选现有 ETF 策略即可交接确切定义和依赖，无需手填回执编号。仅固定定义，不传标签、评价、研究授权，不修改策略设置；必须独立授权 Discovery。隔离合成工程验收与真实旧结果只读兼容分列，#273 用户体验尚待本人。

## 7. 验证、跟踪与复盘

**命名 ETF 首版跟踪选用日线延迟 B。** [#460](https://github.com/ZombieIce/PrajnaTrade/pull/460) 已合入同版合成演练。先核对 [B 的独立账户与时钟](contracts/named-real-forward-data.md#delayed-daily-simulation-mode-b)。数据更新归 Prajna Data，Shadow 只消费已发布数据。下表的通用观测 Build、原时点 A 和命名 B 各有范围。A 的 09:30、15:31 及 18:00 日检不作为 B 的触发条件。真实来源、全窗按版复用、真实验证、准入、账户、调度与实际新增日仍须分别核证。

| 环节 | 已有操作 | 使用边界 |
|---|---|---|
| [Validation](../.github/skills/prajna-validation/SKILL.md) | 在兼容的观测日线流程中，`freeze` 锁定确切研究运行，`run` 按独立授权验证，`history` 与 `report` 核对使用和结果 | 重叠使用需要提示与确认。工作区跨版本统计只沿可信完整链，缺证显示未知。不得把未知报成零 |
| 人工准入 | `admit` 记录明确批准，`release` 查看准入版本 | 核对策略与基准、完整期间及有效回执。结果不会自动批准策略或触发实盘 |
| [Shadow Live](../.github/skills/prajna-shadow/SKILL.md) | `step` 按受检 Build 推进，`update` 同步或补跑，`report` 查模拟账户 | [历史回放和前向模拟](contracts/observed-shadow.md)分开记账，重复推进须避免重复记账。定时唤醒由外部安排，无券商下单 |
| [Retro](../.github/skills/prajna-retro/SKILL.md) | 留下研究记录、复盘结论与修订建议 | 复盘 Skill 不会修改已冻结结果或自动扩大研究权限 |

命名 ETF 的操作者可用 `prajna-validation inspect --dataset 名称 --run 试验名` 复核既有 Development 回执；可加 `--dataset-version` 指定已登记的确切数据集。入库数据不重取、不重切。不读取留出行情、不消耗验证次数。对当时没有运行证明的已完成价格口径回执，`inspect` 与相同选择器的 `freeze` 均返回 `requires_discovery_rerun`（退出码 3）：这不是冻结成功，也不是重跑授权。须先具备支持的受检入口并另获同一 Discovery 范围的执行许可。历史用样不明与零次分开；无法匹配的输入不准入。采用明确的新 `--validation-evidence` 预览及运行（重现原研究时加 `--validation-original-run 原试验名`），在运行前后核实际安装及策略锁，原试验逐一复比三账。受检的新回执可在原父冻结元数据核对后锁定独立验证候选；这不授予 Validation 数据读取权限。命名留出工程演习使用独立合成数据、精确冻结、单独命令授权、限期/撤回、实际保留和受检日分区；只有三账完整可解释才可生合成演习报告，并需人工准入才可读取合成演习版本。真实运行证明入口尚不支持受检生产载入来源，显式真实预览拒绝而不消耗原研究重跑；真实命名 Validation（含历史独立性未核实处理）、真实准入及跟踪仍待验、未授权。合法继承的篮子必须同时核确切子与原父引用，不得重切。

新版个人 `inspect/freeze --personal-validation` 可复用已有确切价格口径回执；若同根合法升级后原始 Data 归属与当前安装不同，另核 Data 对精确父子引用及现权的证明，当前候选和新授权仍绑定当前安装，不继承旧授权、不重取行情、不重切或重跑 Discovery。单独批准后执行个人留出验证，历史未知且非正式认证。真实个人模拟版本人工准入须以同一安装内的完整验证报告为据，明确确认、未知独立性、有效期和准确候选/回执；换版不得沿用准入、不自动重验。同版合成安装已核个人验证 6 个预热日、5 个计分日，三账与复读摘要一致，实际新增用样 1 次（复读不增加；历史总数仍未知）。真实账户与实际前向验收另行完成。 个人授权和暂存均须当次实际 Data 现权（含同归属）；仅受信操作方可在同一持锁范围内完成末检并提交 SQLite，异常回滚、不外曝或延后提交。手工越过范围提交可能留下用样记录，属不支持，不声称底层自动防止。见[内部事务契约](contracts/etf-personal-dataset.md#personal-validation-operator-transaction-boundary)。

**#418 命名 ETF 合成开户审批与工程演练（真实未开放）。** 使用 `prajna-shadow inspect-release --release ID --candidate DIGEST --mode replay|forward` 核对精确人工准入，依赖安装的 #417 核验入口；未装、准入缺失或拒绝时停止。预检不开户、同步行情或运行策略，合成准入不能作为真实前向版本。旧双账命令拒绝命名 ETF 版本；个人 Validation 报告不能自动准入，合成准入须独立人工确认，按治理权威 mode 核验与恢复，不改原普通账。

- **历史回放：** `open-account --mode replay` 仅独立合成开户，需显式批准、批准标识、批准人及未来到期时间；`authorize-replay-data` 明示批准独立合成观察源；`step-account` 逐日用独立授权及幂等 advance ID，`account-report` 查询三账，`pause-account` / `resume-account` 按原准入及审批恢复。无权、过期或撤销拒绝推进，见[独立合成 Data 合同](contracts/named-shadow-replay-data.md)。同版合成安装核准入后历史回放首日通过，不是前向交易日。
- **独立合成前向工程演练：** 使用 `prajna-shadow open-forward-drill` 单独开户审批，`authorize-forward-drill-data` 单独批准独立合成来源，`step-forward-drill` 按 advance ID 推进，`forward-drill-report` 查三账，`pause-forward-drill` / `resume-forward-drill` 暂停与恢复，`revoke-forward-drill-data` 撤回独立数据许可。同版原生合成安装已核首日现金空仓、仅待单不成交，次日合成成交及费用，重复执行、暂停及 Data/准入撤权不额外记账；只有两个合成经济日，`actual_forward=false`。这不是实际新增交易日。
- **时点及证据边界：** [前向来源与时点合同](contracts/named-shadow-forward-timing.md) 区分事实生效、实际收到及实际可查三类证据。上述个人验证、历史回放首日和两日独立演练的同版合成业务证据来自 a4882403，受管 setup 退出 0、业务完成及持久记录已核；外层退出状态未知，不代表整套发布验收。既有观测日线入口和假定结算口径未改变。
- **后续真实待启用账户（源码候选，未实际开户）：** `inspect-forward-release` 只读核精确 R/C/V；`open-forward-account` 单独确认、`forward-account-report` 查询、`revoke-forward-account` 撤回待启用账户审批。三账各自批准的初始现金、空仓、0 经济日账，不启用或推进。`authorize-forward-account-data` / `forward-account-data-report` / `revoke-forward-account-data` 分 `forward` 与 `warmup` 独立用途，要求当前真实来源现权及当前账户绑定，不承接 Validation 或合成授权；`forward-account-daily-check` 只读检查，不产生订单、收益或调度。真实合法 Provider 未配置、历史与前向独立来源未获权，默认拒绝。见[待启用账户、Data 与分时时点合同](contracts/named-real-forward-data.md)。
- **同版真实形态阶段入口（源码候选，真实未开放）：** [受检来源及实际 B1 阶段合同](contracts/named-real-forward-data.md#internal-real-shaped-phase-owner)增加固定的内部 Python `activate_real_forward_account`、`advance_real_forward_opening`、`advance_real_forward_closing`，对应显式 `prajna-shadow activate-forward-account`、`advance-forward-opening`、`advance-forward-closing`。均要求准确 R/C/V/账户；激活单独确认历史/前向授权及有效期，开盘仅断言日期和前一完整链头（首日显式空头），收盘仅断言日期和同日开盘摘要。既有 `forward-account-report` 的 `next_phase`、`next_day`、`last_complete_digest`、`opening_digest` 来自已受检账户状态和权威日历，仅供断言，不是就绪/授权；未经激活、暂停、过期、错过阶段或证据不足不提示可推进，未有摘要为空，撤权仍拒绝。阶段执行必重核，不接受用户自填行情、时点或经济结果。独立历史/前向当前授权、同版 R/C/V/账户、A 专用经济租约、原 Validation Data→两独立来源→同一账户锁与实际末检保持至唯一 SQLite commit；异常零新增。旧 pending 库不自动迁移，真实账户公共 raw connection 与激活后通用 days 拒，改由受检报告。原三账及次日成交价格口径不变，首次开盘空仓不虚构成交；收盘封存完整日和待单，次日只追加当日估值变化、不重读旧日正文。已独立证实停牌方可继承一致的旧估值参考（原日期、账龄及拆分口径），双状态、缺证或冲突不作替代。实际合法 provider entitlement/原始证据核验默认 HOLD；无真实 V、实际开户/激活、真实日账或调度。
- **此内部阶段的分树证据：** c29e9d9 的 12 项定向通过；653dbb6 旧库防护后 3 项；9639187 真实 raw 连接/通用 days 拒绝及停牌 reference 修正后 11 项。三树不是最终树全套累加。B2 独立源测试仅替换最底层许可/原始凭据 hook、实际核本地记录；联合 B1/B3 虚构样例则替换私有 provider open/facts/phase_facts、账户时钟及 RestrictedRunner，实际 A 核验、SQLite 账本和原引擎经济规则参与计算。早期同进程重开证据与后续新进程分开：67c312e 独立 11 新解释器的受管函数恢复及原三账逐项对照通过；211419cf（tree 37d8a80）实际产品 CLI 报告断言链合成单项 1/1、21 新解释器、外层退出 0，两日三账、开收盘各一次丢响应复读、次日各两笔模拟成交、旧断言及撤权拒绝、旧账不重算及零重复 Validation 用样；账户及治理 SQLite 只读复核通过。联调以发明底层源视图、provider I/O、时钟、运行版见证和 worker 替身为限，实际 CLI、A/B1/B3 权界和原引擎参与。原生 OS 隔离预检未通过，本真实形态候选未非编辑安装验收。不得把这些当真实连续经济日、真实留出验证、真实来源许可或发布验收。
- **后续独立合成分时工程验证（源码候选 c9bd34de）：** 一次明确确认分别记录同账户、同版本、同日历的历史预热、开盘和收盘三用途权利；独立激活后，既有原引擎仅按权威交易日推进。09:30 截止的开盘事实决定既有待单的模拟成交；15:31 截止的收盘事实才可完成三账 NAV、收益及下个有效交易日待单。首日无待单不虚构成交；只有开盘已记时无完整 NAV，不重读开盘、不补造收盘。已封存首日历史/估值及跨进程续接，同一合成账户连续两个交易日（含跨周末），不重复读取旧日正文或重算旧日经济。119+1 仅核滚动窗口形状，未做实际 120 日经济验收。
- **后续单次合成日检：** `synthetic-phase-daily-check` 默认关闭；明确使用 `--enabled` 才按内部上海时钟和权威日历检查一次后退出，不接收外部时间、日期、价格或账户状态。08:30 至 18:00 只读；18:00 后核当前日，21:00 若当日尚未尝试或技术中断、未落终态且原截止前证据可核，才可续接。明确缺失、迟到或事实冲突才封存错过终态，撤权/技术故障不冒充市场证据；终态禁止补单或跳日，原待单只供审计。重复、并发及跨时钟回拨/跨午夜不重复写入。已提交收盘与下一日晨报只复读；前日开盘已记但未闭账时只显示异常及已记成交，未知收益仍未知。中文日报包含三账、上个完整日及缺失/迟到/冲突原因，不设系统任务。只对独立合成账户生效，不是实际前向运行。
- **日线延迟模拟 B（已合入，真实前向未验）：** [新账户及日线延迟合同](contracts/named-real-forward-data.md#delayed-daily-simulation-mode-b)沿用原策略/成本/三账，前向权限不从 V 或原 A 继承。独立新账户选择 B，旧 A 模式及账本不迁移。正常在下一交易日早间读取上一交易日的受检日线：以未复权 open 代理结算已封存旧单，以 close 估值；09:10 前只依据已可查的上一交易日及此前数据封存今天待单，次日才结算。首日空仓，独立历史预热为原 N+1 个交易日（前 N 指标窗＋上日参考），不计历史经济日；晚到仅允许核合法旧单，不补今天计划。停复牌、缺失、冲突、权利撤回或跨日不明均拒不造账；同日重复只复读。中文报告区分已结算日、今日待单、现金/持仓/净值、费用/滑点、月度等权和买入持有两基准；及时评估且无订单才是“无新信号”，未评估不得冒称。无真实源、真实开户与调度均 HOLD。
- **独立 B 合成路线（工程演练）：** Genuine synthetic V 经人工合成准入后，`open-forward-drill --mode daily-delayed` 独立审批新账户；Data 专属固定发明来源准备、历史与日线两个用途分别授权及幂等发明时钟推进，不由 Shadow 取行情或接收用户自填行情/时点。之后 `advance-forward-daily --mode synthetic-daily-delayed` 单次推进与 `forward-drill-report --mode daily-delayed` 只读已封存报告，均核同版及当前两用途授权；`data_kind=synthetic`、`actual_forward=false`、`schedule_enabled=false` 不变。实际审批/读写时间与虚构市场时钟分列。真实 B 默认拒绝，合成来源不跨模式提供真实权限。
- **B 两代安装与合成业务证据（分段完成，非整轮全绿）：** 在独立合成受管工作区，旧主线 fa73de19（335 组件）至 a4cdf732（tree 72934b36，345 组件）非编辑安装及原生隔离检查完成。原官方个人合成 V 命令 exit 0，5 个评分日、候选及两基准，一条已知 V 回执；原外层 exit 1，因夹具错误要求日分片路径出现 member-file pread 日志，未实计 V 每片读取次数，不能补称零读取或全轮通过。后缀在同一已安装版本复用这一 V、不重跑，原 88 项与后缀 86 项证据封印保持，独立合成人工准入、B 新账户与 Data 双授权、首日 N6+1 读取 7 包且仅封待单/0 经济日，次日读取 1 包并结算 1 个合成经济日，三账、两基准/费用、重复与报告零新增及零正文、缺首包、撤权、跨真实/旧模式零正文拒绝经已安装命令核实。后缀 exit 0，COMPLETE SHA256 `c4253c8ac9417d6ce765761d7a7b43c83ce5029be00b895f1ab7db8ff32ab66a`；为独立合成业务驱动回执，不是 pytest 全套通过。历史总用样数仍未知，已知记录始终 1；无真实来源/实际开户、调度、真实长窗或正式 Validation。详见[分段验收证据](contracts/named-real-forward-data.md#installed-synthetic-b-evidence-two-segments)。
- **Data 独立 raw 日线及 B 受检来源：** `prajna-data etf-raw-daily preview|authorize|execute|readback|revoke` 的真实路径限定已结束交易日、固定原十二成员、未复权、计划 25 个串行请求。独立上游权益与 Data 单次用户授权同时成立才可新建独占 attempt；中断后不重试，保原包、同值归一化、固定物理发布证明和实际宿主整包收/读回时间。真实上游独立权益核验器未安装，未签审核模板不构成许可，真实执行及授权默认拒绝。raw 就绪不是 B 就绪。B 真实形态采用独立历史版本及固定前向来源序列、不可变每日条目/前序摘要、封存引用的现权元数据复核，首日历史正文须在 09:10 前；真实合法来源、独立开盘状态、份额事件覆盖、历史和前向用途权利仍须分别核证。旧 A、旧合成配方及原 V 数据不变。
- **同版 121 日合成原生验收：** f6a8e04a（tree 629ba5c1）一次非编辑独立安装及原生隔离预检通过，353 个组件一致，独立业务驱动 1/1、外层 exit 0，138 项证据封存。固定原十二成员发明配方，初始 120 预热＋120 Development 计分＋2 个人 Validation 计分；实际个人 V 读取紧邻 120 日预热与两日计分的 daily/status 共 244 个唯一允许分区，已知用样记录 1、历史总数未知、独立性未核，不是正式认证。人工合成准入、独立 B 新账户及历史/日线分别授权后，首日读 121 个唯一历史日包，仅封待单、0 经济日；次日仅读 1 个前日日包，完成 1 个合成经济日，候选/两基准交易数 5/12/12，三账余额/净值、费用/滑点及报告对照通过。独立历史 seed 不冒 raw；仅一个固定合成执行日的原包/归一化同值受检衍生发布、raw receipt 与摘要实际传至 B 账本，后续重复/报告无 raw 正文和经济增量；缺首包、跨真实/旧模式、撤权等七次预期拒绝均 exit 2，无新增受保护正文读取或经济状态。真实宿主收/读回时间与发明市场时钟分列；真实网络请求 0（25 个发明查询），`data_kind=synthetic`、`actual_forward=false`、`schedule_enabled=false`。原生 RESULT SHA256 `ae438c9bb248ef09de6aefb557da386d476876a9eb9eccecbb3c34bac5c6f62c`、COMPLETE SHA256 `8acba1cbf51f9067a5249f9a96013a0a0fb1524cc336d7eb040c1385a358f69a`。以上为该精确代码树的独立合成业务证据，不是完整 CI 或真实连续经济日。
- **证据与未交付：** 后续合成开收盘、跨日合成两日及单次日检为各精确源码候选的分段测试，不是 a488 同版安装的一部分；本次新增真实形态 CLI 阶段及报告断言链尚无同版非编辑安装与原生隔离验收。真实待启用账户实际办理、真实独立 Data 权利及来源、现场收/查时点、真实激活/推进、真实 120 日续接、系统调度及真实新增交易日均 HOLD。QMT/XtData 仅待核候选来源，无接入、许可确认或市场请求。个人研究维持一次明确确认及现权每次核验，不新增每天审批或手工组包。


上述能力已有各自适用的入口。个人三 ETF 研究期间的 70/30 切分只划定数据边界，不代表已在后 30% 完成验证或已经开始前向跟踪。

## 8. 安装、旧版兼容和工程保障

- `prajna-setup` 负责 `init`、`verify`、`repair`、`upgrade`。平台、研究工作区和私有数据分开管理。用 `verify --require-isolation` 检查隔离能力。升级后旧授权不会自动变成新版读权限，撤销前代授权需要可信工作区链。
- [架构说明](agents/architecture.md)与[旧版 CLI](legacy-v1-cli.md)保留 V1 的 `prajnatrade`、`prajnatrade-agent`、快照、研究批次、准入与跟踪路径。旧项目可查 [prajnatrade-research](../.github/skills/prajnatrade-research/SKILL.md)。新研究优先查本文的 V2 分阶段入口，旧项目记录不自动跨版本通用。
- [ML4T 回测适用范围](acceptance/issue-152-ml4t-backtest-verdict.md)限相应研究场景。依赖可用和正式策略验证是两项不同的判断。
- macOS 分组隔离测试将合成工作区放在较浅的独立临时目录。只改变测试目录，旧 Grant 与个人命名入口的运行规则和核验次数不变。
- [CI 规则](agents/ci.md)覆盖基础和 ML4T 环境、导入、代码检查、原生 macOS 隔离及分片汇总。[工程诊断](agents/ci-stability.md)记录脱敏错误类型和超时边界。可选依赖跳过项需按对应验收要求单独核实。CI 通过不能替代真实数据体验。Linux CI 失败时只补充固定类别的诊断提示；不公布异常原文，不改变放行条件或研究能力。

## 9. 如何保持清单与 main 一致

**讨论新需求前**先查本表与当前 main 的差异，再按“用户想完成的操作 → 已有入口与适用数据 → 已验证到哪步 → 最小缺口 → 用户怎样验收”作答。若入口已有，先给可用方法。只讨论会改变用户结果的选择。出现冲突时核对已合入实现和实际验收，标明待核部分并修正文档。

**每次合入 main** 由 Dot 在同一 PR 更新受影响章节与下表。没有用户可见变化也要追加“功能无变化”及核对范围。以 PR 号或唯一变更主题定位，避免要求提交预知自己的 SHA。多次修改同一 PR 只维护一条。合入前独立评审核对入口、限制与证据，合入后 Dot 核对实际树和记录。若直接合入漏记，下一次功能讨论前先补齐。主 Agent 按[分工](agents/delivery.md)做范围与最终裁决。

只保留可公开的能力和证据索引，不写入私有行情、授权标识、本机路径或私人报告。历史条目记录当时变化，当前使用方式以正文为准。

| 合入索引 | 对功能清单的影响 |
|---|---|
| #430 · 字段核验（本地候选） | 在一次字段签收核验内部复用已核摘要。读回和独立汇总仍分别核对，跨次重新计算。个人研究入口、存储、权限和判断口径不变。 |
| #430 · 共用价格投影（本地候选） | 计分子窗和独立篮子可自动选用[同源已提交列](contracts/etf-history.md#independent-history-within-one-original-frozen-archive)，逐次检查独立父来源。新增早期日期按原路径读取，已覆盖日期无需重编或按篮子转换。合成整窗与子窗已对照三账和复读，未改真实工作区。 |
| ETF 数据读取与日线跟踪分工 | 功能无变化。核对命名入库、预热、Validation 与 A/B 边界，纠正 B 的责任票和证据范围。派工、续办和验收共用[八条要求](agents/delivery.md#assignment-checklist)。共用读取是设计目标，未据此启用真实数据或账户。 |
| #418 / #453 · 独立真实形态来源、阶段 CLI 及账本门禁（候选） | 新增显式激活、开盘、收盘断言式 CLI 与既有报告四个只读断言字段；权限与截止不变。虚构底层许可/原始证据 hook 核受检本地源；另独立真实形态联合 fixture 验 A 专用经济租约、同账户实际 SQLite 激活/开收日账与次日重开、旧 schema 与 raw/days 拒绝、停牌参考及当日估值 delta。前驱12、后继3及修正后11项分树；211419cf 实际产品 CLI 合成联调 21 新解释器、两日三账、丢响应复读、旧断言/撤权拒绝，未重复 V 用样；未验真实源、真实开户/运行、原生隔离、安装或调度，实际 provider 默认 HOLD。 |
| #418 / #454 · 日线延迟模拟 B（#460 合入） | 新账户固定 B 模式、独立账本、Data 独占原始日线与独立双源用途授权；前一交易日未复权 open 代理结旧单、close 估值，09:10 前封存当日待单；原三账及成本不变。独立 genuine synthetic 路线和固定虚拟时钟，真实 Data 默认 HOLD；两代非编辑安装与原 V/后缀 B 分段证据见合同（原外层 exit 1，后缀 exit 0）；未开启真实运行或调度。 |
| #430 · 整窗价格 Discovery | 命名冻结复用本次已核的投影事实，计划绑定已提交布局，内存逐账检查与完整存储核验分工。无新增操作。 |
| #427 · 隔离测试临时目录 | 功能无变化。核对旧授权、临时目录隔离、分组完整性与超时拒绝，托管耗时待验。 |
| [#457](https://github.com/ZombieIce/PrajnaTrade/issues/457) · 独立历史登记 | 原归档/现权/原切点/120预热/保护日历不变；`--preview --independent-history`（可选 `--effective-start`）完整时返回确认标识，`--offline --confirm-independent-history` 登记独立新名，再按原 `etf-dataset` 冻结。合成受管入口核定精确日期、重复/冲突/中断/撤回及原始成员与逐日分片范围读取，不改普通父窗缩池。当前候选正式安装、实际登记及真实运行待验。 |
| #418 · 命名 ETF 跟踪内部工程演练（同版合成业务已核） | #417 个人 Validation 合成用样 1 次，复读不增加；同版人工合成准入接历史回放首日。独立合成前向演练另行开户及 Data 授权，两个合成经济日、三账、重复推进、暂停与撤权已核；`actual_forward=false`。外层退出未知，不代表发布验收；真实账户、真实 Data 授权、实际调度、真实新增交易日未交付。 |
| #418/#453 · 独立 Data raw 日线与同版合成 B 121 | 原生一次 1/1、外层 exit 0，独立 121 日 seed 与一个 raw 衍生日包、次日三账、复读及拒绝核实；真实请求 0。真实上游权益核验器未安装，开盘/份额覆盖、独立用途与真实 V/账户仍 HOLD；不改原 A 或原保护区，不是实际前向。 |
| #418 · 后续待启用与合成分时（日检源码候选） | 待启用账户审批/查询/撤回、独立前向与预热授权门槛及只读日检；独立三用途合成开收盘、跨进程两日续接及默认关闭的单次日检已有分段源码测试，终态不补单、次日只读。新整合版未安装验收，119+1 仅形状；真实来源、实际开户及激活、实际运行/长窗/调度 HOLD。 |
| #416 · 场内分红公告日期 | 核对单日期与场内外并列的合成公告；拒绝未确定的场内日期、备选日期、日期范围及不完整字段；缺失或零方案金额不得从其他数字补取，双单位或未知单位不认定事件，不以清算日期补缺失的发放日。没有新增真实来源权限、额外操作或真实含息验收。 |
| #446 · 数据模块依赖 | 采集与版本核验共用原始凭证检查，消除循环导入。入口、读取范围与来源核验时点不变 |
| #446 · 安装兼容 | 移除内核版本安装条件，复核 Azure 字符串和两种安装元数据。锁定包及摘要、写入门槛与研究操作不变 |
| #430 · 本地候选，待合入 | 补充 #438 单写和混合父篮离线子集的引用核验。 合成旧档零下载整理、恢复、按冻结子窗合并连续获准列块已核对。补充内置十三只合成配方的新旧签收重开与缺证拒绝。长窗注册和十二只跨日列块对照只供本机合成联调。本机独立安装和单写合成核验已覆盖。补充 pip 与 uv 主包资源、命名版本离线整理、读取布局回显与引用丢失拒绝。单写生产切换、真实验收与其他平台待验。 |
| #416 / #438 · 冻结区间内的独立起算 | 新试验可按显式交易日限定个人数据集计分与预热；工程只用合成数据，不代表原周期已完成真实含息验收。 |
| #438 · 个人研究交付 | 新工作区复用行情版本、共享保护边界、保存变更参数的试验并跨会话恢复；同频比较只用已保存的共同窗口。后列历史分步记录保留当时状态。 |
| #438 · 受管安装的来源依赖 | 新安装及显式升级按目标版本安装和登记锁定的来源依赖；不更改取数授权、隔离或冻结行为 |
| #438 · 命名篮子共用保护边界 | 同湖共用一个研究切点，来源、成员、预热起点及结果分别固定；不同切分或原始分窗冲突拒绝，留出不进入 Discovery |
| #438 · ETF 成交额精度 | 有界精度规则覆盖合格 ETF，保留历史回执身份和严格隔离；合成边界与既有本机离线质量实测分列，不代表供应商官方舍入规则 |
| #438 · 个人 ETF 取数诊断 | 中止报告区分已归档与待补分窗，披露可证实的脱敏失败阶段；不变更限频、重试、隔离或归档校验 |
| #438 · 同根升级续接命名数据集 | 沿严格安装代际证明原身份，复用已归档分窗并只补缺；不授予新来源权限或跨根迁移 |
| #438 · 受管升级运行布局 | 新代运行环境移出受保护安装目录，保留旧代及同一私有数据根；现有来源隔离检查不变 |
| [#317](https://github.com/ZombieIce/PrajnaTrade/pull/317) | 首版三 ETF 数据、固定周期、阈值研究和相关工程能力 |
| [#412](https://github.com/ZombieIce/PrajnaTrade/pull/412) | 增加独立单 ETF 动量及时间序列诊断 |
| [#415 P0](https://github.com/ZombieIce/PrajnaTrade/issues/415) · 组合研究预览 | 首次建立清单、讨论及合入检查；扩展许可内 ETF 篮子、外部策略、固定周期与命名试验。真实验收见 #414，不以入库代签 |
| [#415](https://github.com/ZombieIce/PrajnaTrade/issues/415) · 离线续研 | 自动定位并复用原切分；新许可可在来源明确允许时长期使用。安装版合成验收与真实 M1 分开 |
| [#415](https://github.com/ZombieIce/PrajnaTrade/issues/415) · M1② 停牌和拆并 | 增加受限估值、公告折算和风险窗口披露。安装版合成回归不代替真实五 ETF 验收 |
| [#415](https://github.com/ZombieIce/PrajnaTrade/issues/415) · M1③ 跨会话恢复与外部 Python | 按登记安装恢复原始回执；验证已有固定周期中的策略身份及外部 Python 执行。合成证据与实际五 ETF M1③ 人验分开。 |
| [#415](https://github.com/ZombieIce/PrajnaTrade/issues/415) · M1③ 旧升级续研 | 原私有许可和固定证据可独立核实时，缺少旧升级摘要不再拦截续研；全历史计数未知不填零。工程回归不代替真实五 ETF 人验。 |
| [#416](https://github.com/ZombieIce/PrajnaTrade/issues/416) · 现金分红首批 | 安装版可选个人研究或严格证据；场内身份与全期权威年报/中报原件可佐证研究级零分配，来源冲突留缺；支持连续估值、应收和到账，保留价格口径；实际本地与 M2 尚待验 |
| E001/E003 · 中文研究复核 | 同一组已封存合成结果通过原有续读、比较入口生成离线交互报告。区分目标/实持、信号/成交、价格/含息；未做真实数值或 M2 体验验收。 |
| [#416](https://github.com/ZombieIce/PrajnaTrade/issues/416) · 本机报告与参数稳健性 | 同口径命名回执可另呈离线 HTML，并按需显示年度、滚动收益和参数覆盖；不改变许可、原切分或收益口径。仅合成工程验证，真实 M2 另验。 |
| [#416](https://github.com/ZombieIce/PrajnaTrade/issues/416) · 研究含息 | opt-in；按区间固化来源、区分同源与独立核验，缺证降级；真实六标的与原生验收另列。 |
| [#416](https://github.com/ZombieIce/PrajnaTrade/issues/416) · 分红公告证据合成合约 | 独立合成样本库区分确认事件、已核实的合成零分红和缺证；共享更正规则接入个人研究证据准备，合成库存本身仍不作真实数据源。不扩大真实事件覆盖，不改旧回执、严格分红口径或 M2 状态。 |
| [#430](https://github.com/ZombieIce/PrajnaTrade/issues/430) · 组合投影热路径 | 功能与口径无变化；省掉同次组合 Discovery 的已验证分区头重复核验，继续在每次行情读取前核验权限和数据。 |
| [#446](https://github.com/ZombieIce/PrajnaTrade/pull/446) · Linux CI 失败提示 | 内部诊断，不改变入库、研究运行或回执。 |
| [#427](https://github.com/ZombieIce/PrajnaTrade/issues/427) · CI 诊断 | 功能无变化。核对测试入口、原生隔离、失败诊断及执行时限，未启用自动回退或 main 选测。 |
| [#427](https://github.com/ZombieIce/PrajnaTrade/issues/427) · Mac 预检候选 | 功能无变化。核对隔离测试、逐项覆盖和异常拒绝。自适应回退默认关闭，演练和生产验收分开。 |
| [#438](https://github.com/ZombieIce/PrajnaTrade/issues/438) · 本机 ETF 组合续接 | 长期偏好、归档逻辑日期复用（含数据端零行情读取的已验证归档视图）、跨版本冻结续接和共同计分比较。合成安装版为工程证据；B2 十三 ETF 真实体验仍待验。 |
| [#438](https://github.com/ZombieIce/PrajnaTrade/issues/438) · 首次切分备选与同日解释 | 自定义切分只预览，不可执行或冻结；原 70/30 及既有研究不变。已保存组合比较补充共同区间与各自数据窗口，非新增基准、资产归因或历史恢复；工程证据为合成。 |
| [#438](https://github.com/ZombieIce/PrajnaTrade/issues/438) · 首次自定义切分确认与续研取证 | 独立 `freeze-cut` 经只读预检及确认固定确切新切点，复用匹配 Build；不执行策略、读取留出内容或替换旧周期。普通自定义建议仍不能直接执行；跨进程定位的合成证据只覆盖固定版本与计分窗口。未验证真实恢复。 |
| [#415](https://github.com/ZombieIce/PrajnaTrade/issues/415) · 513500 拆分证据 | 公开事前/事后公告已核；候选按 1→2 处理 2022-03-29 停牌中的登记份额，不改原价、策略、回执或冻结。合成对照、正式安装版回归、真实复验和 CI 待分别核实。 |
| [#438](https://github.com/ZombieIce/PrajnaTrade/issues/438) · 全新本机个人数据集候选 | 增加命名来源、确认冻结、明确撤回及仅 Development 的 Discovery 选择；不迁移旧工作区。候选工程证据仅限测试替身与拒绝路径，不代表正式十三 ETF 完整验收。 |
| [#438](https://github.com/ZombieIce/PrajnaTrade/issues/438) · 命名历史同批查询复用（候选） | 日历、上市身份和原始源引用按原权限复用，序列、错误停机和行情粒度不变；合成结果不可当真实数据。 |
| 主线 CI 原生 ETF 超时诊断（内部） | 产品能力不变。仅合成 CI 汇总通过用例中正常退出的 run、resume、compare 命令次数及阶段耗时、调用数；超时另附受限失败阶段提示；不改变真实研究入口、授权、隔离、预算或放行证据。 |
| [#430](https://github.com/ZombieIce/PrajnaTrade/issues/430) · 布局验收分流 | 产品、权限和日常研究操作不变。跨平台测试区分支持写入与拒绝写入；原生列布局及安装版撤销有[独立合成验收命令](agents/testing.md#430-etf-layout-and-installed-scope-acceptance)，未执行不算通过。 |
| #446 · 公开旧 Grant 隔离测试排班 | 仅双 Mac 完整测试路线将预先声明的公开重型项独占运行；三组证据共同覆盖全部库存。研究入口、数据及授权不变，托管耗时未验。 |
| [#417](https://github.com/ZombieIce/PrajnaTrade/issues/417) · 命名 ETF 个人 Validation | 选择已有完整价格回执，`inspect/freeze --personal-validation` 核原策略、三账、冻结及当前受管安装，不补签历史运行证明。个人模式单独确认授权并登记用样，按父子原留出及紧邻开发预热复用原三账执行器；独立性未知，不是正式认证，不自动准入。严格路径仍需原运行证明；真实部署及真实执行尚待验收与授权。 |
| [#417](https://github.com/ZombieIce/PrajnaTrade/issues/417) · 个人操作方受管事务 | 个人同归属与前代均核实际当前 Data，受管末检、同锁提交、失败回滚；可信内部 stage 不供外部或跨范围延后提交，手工跨范围可能留用样且不支持。定向合成回归及 a488 同版合成业务证据已核（外层退出未知）；真实部署仍待验。 |
| [#417](https://github.com/ZombieIce/PrajnaTrade/issues/417) · 完整 Data 同根续接与新版个人授权（候选） | 精确核验证据归属及实时来源，当前候选与验证新授权绑定当前安装；保留旧冻结、旧权利和报告，禁止跨版准入、不重跑 Discovery。短合成回归与真实部署分列。 |
| [#417](https://github.com/ZombieIce/PrajnaTrade/issues/417) · 真实个人版本人工准入（候选） | 已完成的个人验证只作原候选依据；`admit --personal-validation --real-market-simulation --acknowledge-unknown --expires-at … --confirm` 须单独确认准确候选和回执、审批人及有效期。留存独立模拟用途准入，仍需同一已核受管安装及当前精确源权限；换 revision 不自动继承验证，不要求用户重跑补签。旧合成和严格路径不变，验证的历史未知和非正式认证不变。准入不是开户、取数、调度或交易权限；真实流程仍待实际验收及用户许可。本地测试仅虚构记录及合成来源元数据。 |
| [#393](https://github.com/ZombieIce/PrajnaTrade/issues/393) · 动量/趋势同样本 | 原单 ETF 入口增加同窗口内置趋势配对；复用因子算子、标签与诊断，无新行情字段或依赖。单 ETF 原价统计，非交易或正式验证。 |
| [#393](https://github.com/ZombieIce/PrajnaTrade/issues/393) · 收盘突破及固定波动组 | 原入口复用内置算子、成熟标签、现有 NumPy/SciPy 诊断；突破状态机按旧 #413 规则确认和间隔去重，报告共同窗口、事件损失与重叠，波动预先固定阈值。未扩大真实量价字段权限。 |
| [#393](https://github.com/ZombieIce/PrajnaTrade/issues/393) · 已存成交量按需研究 | 同一认证日分区按需读取原成交量份数，原价格冻结和窄字段授权双核；原量价表达式、成熟标签、诊断复用，实际覆盖与首窗核算并列。未重复下载、改旧记录、扩到留出。 |
| [#394](https://github.com/ZombieIce/PrajnaTrade/issues/394) · 通用 ETF 因子框架与用户入口 | 复用原有 #393 算子、现有 Data 及收藏；合成覆盖自由标的/窗口、共同参数样本、表达式和固定交接。按冻结数据分组浏览、收藏选择已有策略，不需内部编号；不读额外市场正文、不授予决策权。真实报告仅只读兼容，#273 尚待用户。 |
| [#430](https://github.com/ZombieIce/PrajnaTrade/issues/430) · 个人研究数据复用规范 | 核对 Data、Factor、Discovery、Validation 与 Shadow 职责，区分入库、运行与查看报告的工作。仅更新设计和工程规范，命令、许可与安装行为未变。 |
