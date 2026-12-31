# PrajnaTrade 单包重建

[English](README.md) · [能力与历史记录](docs/CAPABILITIES.md)

[版本与切换边界](docs/architecture/v2-overview.md#scope-and-transition)：合入仓库不会更新现用安装、研究或模拟账户。

本地候选只提供 `prajna-discovery` 和 `prajna` 包。Data 提供获准事实，Factor 只对可见数据求值，Engine 逐日记账，App 记录开发暴露与验证用样。账户和数据工作区分离。

个人研究沿用已经配置的受信目录和已入库的 Development 工作区。以下示例各用自己的输出目录，按名运行。

```sh
prajna-discovery --root "$STOCK_ACCOUNT" run three --stock-workspace "$STOCK"
prajna-discovery --root "$ETF_ACCOUNT" run history-a --etf-workspace "$ETF"
```

把 `run` 改成 `show` 复读，改成 `audit` 验链和核输入。覆盖内换窗、缩池、改参不需重新采集。外部策略须置于仓外并导入 `prajna.contracts`。可选的 ML4T 研究使用已完成的股票开发窗口，调用 `prajna.app.execute(root, "three", workspace=workspace, show=True, research=True)`。仅交付收盘价，不能据此构造完整 OHLCV。

验证、双账和本机看板只完成合成测试。已有合成影账可使用 `board NAME --mode shadow --paired-with REFERENCE` 查看共同收盘。历史操作手册保留原版本语境，旧入口、旧账和正式放行未接管。现用环境保持原状。参见[测试](tests/README.md)。
