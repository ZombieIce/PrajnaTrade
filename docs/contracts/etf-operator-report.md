# 本机 ETF Discovery HTML 报告

这是已保存 ETF 研究结果的只读视图。先在原研究工作区按
[ETF 组合流程](../../.github/skills/prajna-discovery/SKILL.md#etf-portfolio-preview)
查看试验列表，选择原回执。不能用路径、导出的 CSV/JSON 或外部报告代替原回执。
在已有权限内可沿用原来解析研究的参数：

```sh
prajna-discovery etf resume --run band --format html
prajna-discovery etf compare --run band quarterly --format html
prajna-discovery etf compare --run band quarterly --robustness --format html
```

命令输出到 stdout，不自动写文件、不打开网页、不联网。
要保存在本机，可在 Git 和共享目录之外的私有研究目录输出。例如把
`PRIVATE_RESEARCH_DIR` 设为已有私有目录，再运行：

```sh
(
  umask 077
  set -C
  prajna-discovery etf resume --run band --format html > "$PRIVATE_RESEARCH_DIR/band.html"
)
```

退出 0 是完整报告；退出 3 是包含部分结果或失败信息的报告，不能当作
完整可用结果。其他退出码应先看诊断，不应把错误输出当作 HTML。不要提交
或共享本机 HTML。虽然文件不加载网络资源，它仍含私人组合研究结果。

- 单次续读显示原计分区间、回执净值曲线、候选和两个对照、最大回撤、
  波动率、换手与费用。估值缺口断线，停牌标记等详细证据继续读原 JSON。
  比较显示同版本、同区间、同费用和同对照的摘要及失败项，原摘要没有每日净值。
- 比较加 `--robustness` 时，HTML 呈现同一结构化分析的参数覆盖、年度分组收益和
  月末采样的 20/60/120 个计分交易日滚动收益；不启用新扫描。预热不计分，边缘年份不
  年化，不跨估值缺口，不混用价格收益与现金分配总回报。未观察、失败、重复参数格
  及不足样本保留原状态；计算环境不能独立核实时不报告参数邻域效果。默认 JSON 保留
  完整的分析字段和原因。
- 缺失的回执指标标为 **Not recorded**；不把未知总回报、未记录的 Sharpe、
  归因或周期收益推算为既有结果。若记录有合格的现金分红总回报，单列总回报及
  同组成交的价格贡献；价格研究不能当总回报。
- 默认仍为 JSON。HTML 是原结果的筛选展示，不是独立回测；本地重开时继续核对
  工作区、许可与原冻结边界。打开已经保存的 HTML 不会联网复验权限，
  因此它只是当时许可内的私有副本，不等于仍有权继续访问原研究。

安装版合成回归核对净值与已录入的指标、部分与失败、同口径比较、撤销与
输出前到期、字串转义、同源参数显示、分红口径冲突及默认 JSON 不变。没有用本报告进行真实 M2 验收。
