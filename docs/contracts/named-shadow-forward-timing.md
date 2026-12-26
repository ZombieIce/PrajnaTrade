# #453 模式 A 的开盘与收盘时点判定

本文只约束原时点 A 的合成判定。首版跟踪见 [B 日线延迟合同](named-real-forward-data.md#delayed-daily-simulation-mode-b)。
A 的观察窗口和调度时间不适用于 B。A、B 的实测和账本分开。

本节点只有纯合成时点判定与短测试。未启用真实来源、账号、开户、前向决策、调度或行情查询，不改变现有 Discovery、Validation 或独立 synthetic replay。真实来源、许可、精确字段及实际可查询时延均未验，不得把下述合成 ready 当作授权或实际前向证据。个人研究不需要购置新行情产品方可理解本合同。

## 真实来源：许可及可用时点仍待确认

- [BaoStock 官方 Python API](https://baostock.com/mainContent?file=pythonAPI.md) 的 ETF 日K接口提供交易日、代码、开高低收、前收、量、额、复权状态、交易状态等日线字段。证券代码/状态接口同日K在闭市后更新，当日尚未更新可成功返回空集。未找到该文档对 ETF 数据在上海 **15:31** 前完整、及时、可查询的保证；历史查询成功、日期或源端宣称收盘时间皆不证明本机实际实收与查询。已有历史研究许可不自动转为实时机器处理许可。
- [上证所 Level-1](https://www.sseinfo.com/services/assortment/level1/) 与 [深市基本行情](https://www.szsi.cn/cpfw/fwsq/hq/jb.htm) 官方说明均包含基金即时行情。可进一步核对授权产品、收盘及开盘状态字段、数据修订和端到端接收能力，但即时产品不等于本账户已获这些权限，也不自动保证实际本地时点。[沪市许可产品](https://www.sseinfo.com/services/assortment/market/) 和 [深市许可](https://www.szsi.cn/cpfw/fwsq/hq/index.htm) 需独立核实。上证智能数据[产品说明书](https://bsp.sseinfo.com/admin/static/public/2024-06-07/077883aa85fc4bdda0e62baa76e7dece/%E4%B8%8A%E6%B5%B7%E8%AF%81%E5%88%B8%E4%BA%A4%E6%98%93%E6%89%80%E4%B8%8A%E8%AF%81%E6%99%BA%E8%83%BD%E6%95%B0%E6%8D%AE%E6%9C%8D%E5%8A%A1%E4%BA%A7%E5%93%81%E8%AF%B4%E6%98%8E%E4%B9%A6.pdf#page=4) 所说的盘后 18:00 增量历史同步更不能证明 15:31 的及时性。
- [Tushare 通用行情接口](https://tushare.pro/document/2?doc_id=109) 也未证明 ETF 15:31 及时性；普通股票/指数的日数据更新时间段不能外推为 ETF 或本地可查询承诺。

真实启用前，用户须明确同意独立实际模拟账户和 Data 使用。核实提供商合法许可、地域及用途、程序接收/本地私有保留/模拟研究、指定 ETF 字段、读取期限和撤回机制。首交没有采购、外部接洽、真实授权或现场行情探测；缺少证明保持 HOLD。记录来源版本、条款版本/批准记录、账户有效期和使用边界；不复用 Discovery/Validation 的旧数据许可。

## 所需数据与证明

未来可信 Data 层（不是策略、CLI 自报或本模块）从精确批准 R/C/V、account/account-approval、data-authorization、owner/workspace、source/version、独立市场日历版本及指定成员/字段推得当日。只用前向独立获准数据，不开启原保护期、整成员文件或 Validation 权限。Data 必须在选择/读取前后、计算及提交前复核当前许可与实体。前向开盘只接受有证据的该交易日原始未复权开盘与明确停复牌状态；不把日终状态倒作开盘状态，不声称实际成交。日终判断至少需完整成员的未复权开/收、状态、时点、前收及适用的可靠股息/股份行动信息和既有批准的历史预热；缺数据不补价、不推断无股份事件。策略只接收规范化已授权投影；不提供原始包、分区路径、市场根或句柄。真实分红、股份转换、开盘资格、预热许可须另经现有经济/数据合同核验；本分类器只处理当个交易日的观察时点，不替代前述金融事实。

每个必需事实须留源原件或合法本地版本摘要、事实摘要、真实收件摘要和读取相同版本/值的查询摘要，区分 `effective_at`（事实本身生效）、`received_at`（实际本地收到）、`queryable_observed_by`（实际读到已存相同内容）的实测时间。截止前收到但截止后才证明可查询，仍是迟到；无查询证明仍是缺失。源不可给出真实发生时点或仅有日线日期时，不设默认时间。后取得的数据按真实时间归档，不能写成提前取得。不可变证据版本/撤回与已提交 head 必须由获准 Data/账户层核对。

## 纯合成内部分类接口与调度

`classify_synthetic_forward_timing` 仅接收模拟过上述受验接口的**元数据**，不接受任何价格值或原始数据。`calendar`, `session`, `source_version`, `required`, `observations`, `scheduled_phase`, `job_at`, `prior_status` 均为测试/内部工程输入。`required` 是精确非空字段身份集合；每个存在的 `observations[key]` 只持 `source_version`, `packet_digest`, `fact_digest`, `receipt_digest`, `query_digest`、三个时钟。receipt/query 对应摘要及时间必须同时有或同时无；顺序异常、未知字段/来源/额外输入拒绝。缺事实不填零。输出 per-key 状态、缺晚字段、时间、source/calendar/archive摘要、固定中文状态及 synthetic-only 标签；只检查元数据结构与一致性，**不能验证实际源或任何权限**。不把自造的摘要/时钟当成为真实证据。`may_compute_decision` 只是合成判定结果，`actual_forward=false`、`authority_granted=false`、`opening_eligibility_verified=false` 始终固定。

| 合成处理槽 | 实际作业与条件 | 结果 |
| --- | --- | --- |
| 18:00 | 当交易日 18:00 至 21:00 前，所有必需事实真实收件和完成查询均 <= 15:31，且该日尚无已提交或已错过记录 | `ready`，仅表示合成输入可处理 |
| 18:00 或 21:00 | 迟收到、迟查询、缺事实、缺收件或缺查询 | `late`/`missing`，本次决策 `missed`；不产生补造订单 |
| 21:00 | 同交易日 21:00 以后，若前一处理没有终态、且完整证据可证截止前真实可用 | 允许合成就绪；如果已有 `missed` 或 `committed`，保持终态，不复活、不重算 |
| 次交易日 08:30 | 精确独立日历的下一交易日至少 08:30，延至开盘后另标 `recovery_late` | `recovery_only`，仅恢复已提交状态/待单及预警，决不补造前日决策 |
| 其他/休市 | 不在上述处理窗口，不使用自然日加一推定交易日 | `not_due`，不推进账户 |

这不是实际调度，也不认定 18:00 或 21:00 有真实行情。实际账户必须在独立授权、来源、交易日、当前开盘证明和不可变状态同事务下核验，才能根据真实接口另作模拟决策；同 advance ID 幂等，暂停/撤回时拒绝、缺值无发布、不回补已明确错过的日决策。本候选只实现这一纯合成时点状态面。
