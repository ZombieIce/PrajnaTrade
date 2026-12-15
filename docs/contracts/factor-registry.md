# Factor declarations and independent study starts (#248)

For typed planning and synthetic previews after resolution, see
[Expression v1](factor-expression.md).

Use the installed `prajna-factor` on the trusted host. This **synthetic**
walkthrough needs neither a Strategy Package nor a market library. Run from
the checkout with the installed executables on PATH.

```sh
ws=$(mktemp -d)
factor() { action=$1; shift; prajna-factor "$action" --workspace "$ws" "$@"; }
spec=$(cat examples/factor-synthetic.json)
factor resolve --factor momentum
factor register --factor momentum --definition "$spec" >"$ws/first"
v1=$(python -c 'import json,sys; print(json.load(sys.stdin)["version"])' <"$ws/first")
factor alias --factor momentum --alias mom
factor resolve --factor momentum
factor start --factor mom --parameters '{"days":7}' --hypothesis synthetic >"$ws/study"
id=$(python -c 'import json,sys; print(json.load(sys.stdin)["study_id"])' <"$ws/study")
next=$(printf '%s' "$spec" | sed 's/close \/ lag(close, days)/lag(close, days) \/ close/')
factor upgrade --factor momentum --previous "$v1" --definition "$next"
factor deprecate --factor momentum --version "$v1"
factor versions --factor mom
factor resolve --factor mom --version "$v1"
factor resume --study "$id" >"$ws/resumed"
cmp "$ws/study" "$ws/resumed"
```

The first resolution selects the read-only built-in (20 sessions).
After registration the workspace definition (5) shadows it. Select
`--scope builtin` explicitly to bypass that conflict. The second version
inverts the ratio; the alias follows the canonical name. Old versions
remain directly addressable, with lifecycle **Deprecated** when applicable.
The pinned study still has the original formula, 7 sessions, original
resolution and hypothesis. It is **Untested**, not a completed study.
A duplicate registration/alias, stale `--previous`, unrecognized field,
wrong unit or `--parameters '{"days":0}'` returns a blocked result.

To execute a standalone synthetic window of a pinned Python declaration,
use the separate [restricted Python operator](python-factor.md). None of
the registry actions above execute submitted code.

## Draft, publication and archive

A `draft` saves an immutable, structurally valid definition for inspection.
It does not publish a factor or replace a visible registered default. Use
`versions` to list pending drafts after published history, and
`resolve --version SHA` to inspect one. Publish exactly that declaration
with `register` or, for a new version of an existing name, `upgrade` with
the last **published** SHA as `--previous`. Editing a draft creates another
content ID. To retire a published version use `deprecate`, then `archive`.
Deprecation allows explicit historical selection. Archive retains the
definition but prohibits new starts and operator previews with that version.
Neither state rewrites any study or assigns an empirical evaluation.

Continuing in the temporary workspace above:

```sh
factor draft --factor demo --definition "$spec"
factor versions --factor demo
factor register --factor demo --definition "$spec"
factor start --factor demo
factor deprecate --factor demo --version "$v1"
factor archive --factor demo --version "$v1"
factor resolve --factor demo --version "$v1"  # inspection only
factor start --factor demo --version "$v1"    # blocked, exit 2
```

## Visibility and identity

- Names are lower-case identifiers (up to 64 characters). With
  `--for-strategy ID`, priority is strategy-private, workspace, built-in;
  without it only the latter two are visible. `resolution_path` lists all
  matches in order. Explicit `--scope` narrows lookup first. Select the
  version **within** that namespace, by full SHA or newest non-deprecated
  registration. No silent fallback across namespaces if the version
  is missing or all local versions are retired.
- Register/import a JSON declaration or add an alias in the same scope.
  Aliases cannot shadow another local name. Upgrade the canonical name
  against the last registered SHA (even if deprecated). Retirement is
  per canonical name, not per formula. Declared versions and study records
  are content-addressed, checked on read, and never rewritten by upgrades.
- Workspace writes create private `PrajnaFactors/` on demand. Private writes
  require **both** `--scope strategy --for-strategy ID`, an existing matching
  Strategy Package, and permission to change its seal. They add files under
  that package's `factors/`; as with any package asset change, prepare a
  new environment lock when required. Use the same `--for-strategy` context
  to resume a private study. Keep these roots and `PrajnaData/factor_studies/`
  in private backups, separate from the market-only backup.
- `version` fingerprints the entire declaration. `calculation_id` binds the
  formula (exact source), kind, effective parameter values, typed inputs,
  output, price basis, timing, history, quality and dependency pins. Alias,
  source attribution, display name, description, family, namespace and
  lifecycle are not calculation inputs. An ID alone is **not** a cache
  key or an authorization. The original declaration, chosen alias,
  scope, version, lifecycle and parameters are pinned at study start.
  Repeat starts with identical content reuse the same study ID.

## Declaration contract and limits

Use [the JSON example](../../examples/factor-synthetic.json) as the template.
Only `description` and `display_name` are optional. `kind` is `expression`
or `python`; `formula` is inert text. `history` is positive sessions
(including today) or `infer` for expressions. Scalar constraints use
`type` (integer, number, boolean, string), required `default` and optional
numeric minimum/maximum. Inputs use [catalog](field-diagnostics.md) field
names and units. Output shape is Asset, Pair, Market or Matrix. Use number
or integer for numeric units (including score/count), boolean for flags,
string for classifications and codes. Price basis is raw, pit_adjusted,
retrospective or total_return. Timing and quality are declarations, not
enforced execution rules at this step. Upstream entries map local symbols
to full version SHAs, compute entries map dependency names to exact version
strings. Registration records declarations only. No packages are downloaded
or certified.

## Pinning upstream definitions

At `start`, each upstream symbol names a factor or alias, and the SHA
selects its exact declared version, using its default parameters. Resolve
each edge in the declaring factor’s scope context: a shared definition cannot
acquire private overrides from the caller. A higher-priority published name
with a different pin blocks selection rather than silently switching scopes.
Missing, draft-only and archived dependencies block new study creation.
Traversal is bounded to 64 upstream edges on the longest path (including
shared suffixes) and 256 distinct bindings. One binding is the declaring
strategy context or shared context, requested symbol, and exact version.
A private and a shared parent can therefore record the same built-in
twice. This preserves both lookup contexts; these are not two evaluations.

For example, continuing after the initial walkthrough, build a synthetic
definition referring to the **first** momentum SHA via its alias. Deprecation
does not invalidate that explicit pin:

```sh
derived=$(python -c 'import json, sys
d = json.loads(sys.argv[1])
d.update(formula="mom", inputs={}, parameters={})
d["dependencies"]["upstream"] = {"mom": sys.argv[2]}
print(json.dumps(d))' "$spec" "$v1")
factor register --factor derived --definition "$derived"
factor start --factor derived  # inspect upstream, definition_pinned, computed=false
```

New composite studies use `factor-study-v2`, freezing exact resolutions
in `upstream` (dependencies first). Resume checks the graph and identities
without following live names. Study IDs for standalone definitions and
historical v1 studies are preserved. Legacy v1 pins alone do not certify
resolved dependencies. A lock is not expression planning (#249), selection
of an authorized research cycle, or first evaluation (#321).

For operator consumers use `prajna_core.factor.registry.resolve_factor`
with resolved workspace roots, name and optional namespace, strategy_id,
version and parameters, or `resume_study(roots, study_id, strategy_id=...)`.
Only the trusted operator reads these definitions. Do not expose private
archives or paths to research processes. No expression evaluation, Python
execution, cycle creation, data access, Validation,
decision qualification or orders in this slice.

No new packages. Reuse the V2 workspace and package guards, field catalog,
canonical digest, archived-byte verification, atomic writer, jsonschema
and packaging. Strategy registration alone requires a package and does
not separate local aliases, scoped factor lifecycles or parameterized
factor identity, hence the separate registry. Exercise the offline CLI
and wheel via `pytest -q tests/test_v2_factor_registry.py tests/test_workspace_setup.py -m "not isolation"`.
