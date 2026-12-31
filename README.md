# PrajnaTrade

[简体中文](README.zh-CN.md) · [Capability history](docs/CAPABILITIES.md) · [Tests](tests/README.md)

[Installed, independent and candidate scopes](docs/architecture/v2-overview.md#scope-and-transition). A repository change does not upgrade an installed workspace.

This local rebuild ships a single Python package, `prajna`, and one command,
`prajna-discovery`. It reads an admitted Development window from an existing
workspace, records exposure and runs daily accounting under an independent root.

```sh
prajna-discovery --root "$STOCK_ACCOUNT" run three --stock-workspace "$STOCK"
prajna-discovery --root "$ETF_ACCOUNT" run history-a --etf-workspace "$ETF"
```

Use the same arguments with `show` to read a report or `audit` to check
history and input integrity. Keep external strategies outside the checkout.
Optional ML4T research views expose the scoped closes on completed stock runs.
Validation, paired Shadow tracking and the loopback board are synthetic only.
Existing accounts, production intake and formal review stay with their original
installation. Historical documentation describes its original release.
