# Changelog

## 1.5.1 (2026-12-06)

Post-canary independent code review fixes (`4× claude-sonnet-5-5 xhigh` via `claude-consultores` + empirical probes on Rust `1.100.1`). Guide stays at `1.5.0`.

- `tools/check.sh` (`L1-001`): omit `CARGO_BUILD_WARNINGS=deny` on `run_clippy()` while any workspace package has an active rustc-level ratchet (non-`clippy::` lint), preventing Cargo's build-wide warning denial from failing dependent crates on a path dependency's ratcheted backlog warnings (`-D warnings`, `-F ...`, and the `E0602` / `unknown lint` check remain active; `CARGO_BUILD_WARNINGS=deny` stays enabled when no rustc-level ratchet is active, including clippy-only ratchets).
- `tools/check.sh` (`L1-002`): exclude `dylib` from the `has_doc` library target-kind set (`{"lib", "rlib", "proc-macro"}`) so `test.runner = "nextest"` workspaces whose only library targets are `crate-type = ["dylib"]` skip `cargo test --workspace --doc` instead of failing with `no library targets found`.
- `tools/policy.py` (`L1-003` / `EXT-CODEX-001`): include transitive in-workspace path-dependency members (including `[workspace.dependencies]` inherited via `workspace = true`, while honoring `workspace.exclude` and stopping at nested `[workspace]` roots) in `base_member_manifests()` so `P02` preserves base lint baselines when implicit workspace members are renamed or relocated.
- `tools/policy.py` (`L2-001`): make `collect_flow()` scan continuation lines incrementally in linear time `O(total chars)` (calling `yaml_flow_split()` once on the assembled buffer) and replace `YAML_KEY`'s lazy quantifier with a possessive `[^:]*+` to prevent quadratic CPU blowup on adversarial workflow files.

## 1.5.0 (2026-12-01)

Rust `1.100.1` readiness, Cargo 1.100 lint & supply-chain hardening, Miri cache secret-leak floor, and 3-digit minor-version test coverage. Guide advances from `1.4.0` to `1.5.0`.

- Rust `1.100.1` toolchain & CI tool pins (`scripts/install.py`, `.github/workflows/self-test.yml`, `.github/workflows/rust-ci.yml`, `tools/check.sh`):
  - Bump default `--stable` toolchain for new profiles and `self-test` CI from `1.97.0` to `1.100.1` (avoiding the `1.100.0` const-`Iterator` inference regression fixed in `1.100.1`).
  - Bump `taiki-e/install-action` to `v2.90.12` (`43dc658ea8a4fa76c68a84c0acd17c34169b6e2a`) and `cargo-nextest` from `0.9.97` to `0.9.152` (bringing Cargo 1.100 V2 `build-dir` handling and archive hardening; `Swatinem/rust-cache` `v2.9.3` already supports V2 `build-dir`).
- Cargo 1.100 & security enforcement (`tools/policy.py`, `tools/check.sh`):
  - Sanitize `CARGO_BUILD_WARNINGS` and `CARGO_RESOLVER_INCOMPATIBLE_PUBLISH_AGE` in `check.sh`, and run `run_clippy()` with `CARGO_BUILD_WARNINGS=deny` so Cargo manifest warnings (honored from Cargo 1.97; for example `cargo::unused_dependencies`, `cargo::unknown_lints`) fail CI consistently alongside `-D warnings`.
  - Recognize the native `cargo::` lint namespace in `lint_enforced_without_ratchet` (`tools/policy.py`), complementing automatic `P02`/`P04` enforcement of `[workspace.lints.cargo]` / `[lints.cargo]`.
  - Enforce `MIRI_MIN_NIGHTLY = "nightly-2026-09-22"` in `P00` when Miri runs (closing the 2026-09-21 Miri PR `#5337` secret-leaking `target/` cache advisory).
  - Close a `P05` bypass where `[profile.<name>] slow-timeout.on-timeout = "pass"` in `nextest.toml` was only blocked inside `[[profile.<name>.overrides]]`.
  - Guard `P15` against unquoted two-part Rust versions (`toolchain: 1.100`, `msrv: 1.100`, `RUSTUP_TOOLCHAIN: 1.100`) in `.github/workflows/*.yml` that YAML 1.1 truncates to float `1.1`.
  - Guard `P11` against unprotected shadow `.config/deny.toml` files (discovered by `cargo-deny 0.21+`) and pass `--config <deny.toml>` explicitly in `check.sh deny`.
  - Tighten `VERSION2`/`VERSION3` to ASCII without leading zeros, enforce calendar date validation on `toolchain.nightly`, reject `schema = true` / `workspace.dir = "/"` / symlinked `crates.*` & `fuzz` paths, require `clippy.toml` `msrv` and `rustfmt.toml` `edition`/`style_edition` to be TOML strings, reject duplicate `clippy.toml`/`rustfmt.toml`, close `stringify!(#![forbid(unsafe_code)])` crate-lint spoofing, `[adoption]` deletion bypass in `P02`, sibling `#[cfg(test)]` `P09` spoofing, and `workflow_triggers` flow/anchor/multiline bypasses.
  - Sanitize `RUSTFMT` and `CLIPPY_CONF_DIR` in `check.sh`, restrict `extra` args in `test`/`doc`/`msrv` to feature flags only, add `defaults.run.shell: bash` to `rust-ci.yml`, include `/docs/rust-policy/AGENTS.rust.md` in `templates/gitattributes.block`, and tighten `install.py` (`unsafe_code` requires `forbid`, per-key manifest fallback, clean `git status` exit check), re-validate the effective Miri nightly (format, calendar date, floor) before every `check.sh miri` invocation, use normalized `crates.*` paths for `--edit-sources`, and resolve `edition`/`rust-version` with Cargo precedence in `install.py`.
- Guide, templates & docs (`guide/rust-guide.md`, `guide/rules.toml`, `templates/`, `README.md`, `docs/`):
  - Re-verify M03 and M05 empirically on Rust `1.100.1` / Clippy `0.1.100`, document `[lints.cargo]`, `CARGO_BUILD_WARNINGS=deny`, RFC 3923 `min-publish-age` cooldowns, stabilized `!`, `core::mem::DropGuard`, core `Allocator` API, Rust 1.98–1.99 FFI/layout/formatting additions and `Box::leak` unleaking guidance, and Miri `nightly-2026-09-22+`.
  - Document `bans.std-replacements` in `templates/deny.toml`, parameterize `templates/rustfmt.toml` edition comment, fix stale `three baseline lints` text in `install.py`, and align `mbras/rust-policy` / `docs/rollout.md` references.
- **Upgrade notes (`1.4.x -> 1.5.0`):**
  - Required for every consumer, whatever `toolchain.stable` is pinned:
    - `check.sh clippy` now always exports `CARGO_BUILD_WARNINGS=deny`. Cargo honors it from Rust 1.97, so on any `toolchain.stable >= 1.97` every Cargo warning the pinned Cargo emits (for example `redundant_homepage`, and `unused_dependencies` where available) fails CI. Fix the warnings, or configure the corresponding `[lints.cargo]` levels explicitly.
    - If Miri runs (non-empty `crates.unsafe_allowed`/`miri_args`), set `toolchain.nightly` to `nightly-2026-09-22` or later in `rust-policy.toml` **before** running `scripts/install.py`; the installer rejects older pins on existing profiles, and `check.sh miri` rejects an older effective nightly, including one passed through `NIGHTLY`. Then follow the [Rust Security Response Team advisory](https://blog.rust-lang.org/2026/09/21/github-actions-leaking-secrets-when-miri-output-is-cached/): delete GitHub Actions caches that may contain Miri `target/` output and rotate any credentials exposed to those jobs.
    - Quote Rust version values in workflows (`"1.100"`, `"1.85"`) and remove or protect any shadow `.config/deny.toml`.
  - Optional: existing profiles keep their recorded `toolchain.stable`; only new profiles default to `1.100.1`. Moving an existing pin to `1.100.1` is a separate change (avoid `1.100.0`, which has the const-`Iterator` inference regression).

## 1.4.1 (2026-12-01)

Post-council security & correctness hardening closing all 12 findings (`C-01`–`C-12`) from the 4-agent review council (`2× claude-opus-5-5 xhigh` + `2× claude-sonnet-5-5 xhigh`). Guide stays at `1.4.0`.

- `templates/deny.toml`, `guide/rust-guide.md` (`C-01`): replace invalid `[bans] deny` `deny-features` key with `[[bans.features]]` (`crate = "tokio"`, `deny = ["full"]`), verified against `cargo deny check bans`.
- `[fuzz]` hardening (`tools/policy.py`, `tools/check.sh`, `.github/workflows/rust-ci.yml`, `C-02`, `C-03`, `C-08`):
  - Require `"fuzz"` in `adoption.checks` and exact `parent in fuzz_dirs` for `P17` nested-manifest exemption; require non-empty `fuzz.dirs` when `"fuzz"` is adopted; enforce `P02` monotonicity on `(dir, target)` fuzz targets (override via `fuzz-drop:<dir>:<target>`); audit `[patch]`/`[replace]` in `fuzz/Cargo.toml`; protect `/<fuzz-dir>/` under `P16` CODEOWNERS.
  - Reject leading-dash fuzz target names (`--help`) via `[A-Za-z0-9_][A-Za-z0-9_-]*` in `P00` and runtime validation in `check.sh`; run `cargo fetch --locked --manifest-path` before `cargo fuzz run`/`cmin`.
  - Cap `fuzz.nightly_seconds` at `2700` to fit within `timeout-minutes: 60`, disambiguate fuzz corpus cache keys (`fuzz-corpus-v1-dir-...--target-...--`), and include `${{ strategy.job-index }}` in crash artifact names.
- `nextest` & env hardening (`tools/policy.py`, `tools/check.sh`, `C-04`, `C-05`, `C-09`):
  - Allowlist top-level keys in `nextest.toml` (`P05`), blocking `experimental`, `scripts`, `profile.*.scripts`, and `slow-timeout.on-timeout = "pass"` without a `cargo-config` exception.
  - Sanitize all `PROPTEST_*` variables via `compgen -v` plus `SNAPSHOTS` in `check.sh`; skip `cargo test --workspace --doc` on bin-only workspaces under `nextest`.
  - Read `nextest_ci_profile` / `nextest_nightly_profile` strictly from `<ws_dir>/.config/nextest.toml`.
- Polyglot, `crates.pure`, upgrade ergonomics & docs (`tools/policy.py`, `scripts/install.py`, `scripts/release.py`, `guide/rust-guide.md`, `README.md`, `CHANGELOG.md`, `C-06`, `C-07`, `C-10`–`C-12`):
  - Pass `--locked` to `cargo metadata --all-features` when `Cargo.lock` exists (`C-06`), compare `P02` lints against the base commit's `workspace.dir` (`C-07`), warn instead of failing when `clippy.toml` `msrv` matches `toolchain.msrv` (`C-10`), add `Upgrade notes`, anchor version checks in `release.py`, reject `--workspace-dir /` and symlinks in `install.py`, fix `check.sh` `usage()` line range, and update `README.md` / `guide/rust-guide.md`.
- Self-test suite expanded to 208 Python tests (`14 + 91 + 29 + 9 + 32 + 33`).

## 1.4.0 (2026-11-30)

Polyglot workspaces, mechanical Functional Core enforcement, first-class fuzz/nextest/proptest support, Tier-2 nightly depth, and Modern Rust Architecture guidance. Guide advances from `1.3.0` to `1.4.0`.

- Polyglot workspace support (`tools/policy.py`, `tools/check.sh`, `.github/workflows/rust-ci.yml`, `scripts/install.py`):
  - Add optional `[workspace] dir = "rust"` in `rust-policy.toml` (and `--workspace-dir` in `install.py`) so polyglot repositories with a Rust workspace in a subdirectory can adopt `rust-policy` without reorganizing. `Swatinem/rust-cache` receives `workspaces: ${{ needs.plan.outputs.workspace_dir }}`, and `P16` protects `ws_dir/deny.toml` when present.
- Mechanical Functional Core boundary (`tools/policy.py`, `P07`):
  - Add optional `[crates] pure = [...]` in `rust-policy.toml`. `P07` inspects the transitive normal/build dependency graph via `cargo metadata` and fails if any pure crate pulls in forbidden I/O or async runtime crates (`tokio`, `async-std`, `smol`, `reqwest`, `sqlx`, `diesel`, `axum`, `actix-web`, `tonic`, `hyper`, `ureq`, `postgres`, `rusqlite`).
- First-class `[fuzz]` and `nextest` support (`tools/policy.py`, `tools/check.sh`, `.github/workflows/rust-ci.yml`, `templates/CODEOWNERS.block`, `templates/rust-policy.toml`):
  - Add `"fuzz"` check in `adoption.checks` plus `[fuzz]` (`dirs`, optional `sanitizer = "address" | "none"` — `"none"` forbidden when `crates.unsafe_allowed` is non-empty — and `nightly_seconds = 60..=3600`). `policy.py` auto-discovers every `[[bin]]` target from declared `fuzz.dirs`, enforces `P14` on `<dir>/Cargo.lock` when `"fuzz"` is adopted, and exempts declared fuzz manifests from 180-day `nested:` exceptions in `P17`. `check.sh fuzz` + `rust-ci.yml` `fuzz` job run read-only corpus replay (`-runs=0`) on PRs and timed fuzzing + `cmin` + default-branch-only corpus cache save on `schedule` (with explicit `--target` host triple, `RUSTUP_TOOLCHAIN`, SHA-pinned `actions/cache/{restore,save}` and `actions/upload-artifact`, and post-execution `POLICY_FILE_SUMS` re-verification).
  - Add `nextest.toml` to `PROTECTED` / `PROBES` (`P16`) and `templates/CODEOWNERS.block`, validate tracked `nextest.toml` / `.config/nextest.toml` in `P05` (forbidding `default-filter` and `retries > 0` at both `[profile.*]` and `[[profile.*.overrides]]` levels without a `cargo-config` exception), and sanitize all `NEXTEST_*` environment variables in `check.sh`.
  - Add optional `[test] runner = "cargo" | "nextest"`. When `"nextest"`, `check.sh test` runs `cargo nextest run --workspace --locked` (auto-selecting `--profile ci` or `--profile nightly` on `schedule` when defined) followed by `cargo test --workspace --doc --locked` (retaining the ignored-doctest guard), and `rust-ci.yml` installs `cargo-nextest@0.9.97` automatically.
- Static hardening & Tier-2 CI depth (`tools/policy.py`, `tools/check.sh`, `.github/workflows/rust-ci.yml`):
  - `P06`: validate `clippy.toml` / `.clippy.toml` (`disallowed-methods`/`disallowed-types`/`disallowed-macros` must each carry a non-empty `reason`; reject duplicate `msrv` key).
  - `P15`: add `issue_comment` to `PRIVILEGED_TRIGGERS` alongside `pull_request_target` and `workflow_run`.
  - `P17`: reject committed pending snapshot files (`*.snap.new`, `*.pending-snap`).
  - `tools/check.sh`: sanitize `TRYCMD`, `NEXTEST_*`, `PROPTEST_CASES`, `PROPTEST_MAX_SHRINK_ITERS` and `PROPTEST_DISABLE_FAILURE_PERSISTENCE`; run `cargo miri setup` and forward both `PROPTEST_DISABLE_FAILURE_PERSISTENCE=true` and `PROPTEST_CASES` (`16` PR / `64` nightly) into Miri via `MIRIFLAGS`; support dual-pass Miri Tree Borrows + strict provenance when `MIRI_TREE_BORROWS=1`.
  - `.github/workflows/rust-ci.yml`: activate Tier-2 depth on `schedule` runs (`PROPTEST_CASES=20000`, `MIRI_TREE_BORROWS=1`, timed fuzzing + `cmin`) and add `Swatinem/rust-cache` to the `miri` job.
- Guide, templates & release integrity (`guide/rust-guide.md`, `guide/rules.toml`, `templates/*`, `scripts/release.py`):
  - Guide `1.4.0`: add Modern Rust Architectures table and crate-boundary guidance in Section 2 (Functional Core / Imperative Shell & Sans-I/O, Vertical Slice, Tokio Actor Model, DOD/Arenas, Pragmatic Multi-Adapter + `deny.toml` `wrappers` ACL, type-driven invariants, algebraic `proptest`), Edition 2024 ergonomics (`async || {}`, `let` chains at 1.88+ MSRV), and crates.io OIDC Trusted Publishing in Section 13.
  - `templates/clippy.toml`: enable `allow-{unwrap,expect,panic,indexing-slicing,dbg,print}-in-tests = true` by default; `templates/deny.toml`: add commented opt-in ACL `wrappers`, `openssl-sys`/`native-tls` and `[[bans.features]]` (`tokio/full`) guardrails; `templates/AGENTS.block.md` & `templates/CLAUDE.block.md`: bump to `1.4.0` with Done criteria, objective Stop Rule, expanded blind-bless prohibition, and literal placeholder secrets rule.
  - `scripts/release.py`: enforce cross-file version synchronization across `VERSION`, `guide/rules.toml`, `guide/rust-guide.md`, `templates/AGENTS.block.md`, `templates/CLAUDE.block.md`, `README.md`, and `CHANGELOG.md`.

### Upgrade notes (`1.3.x` -> `1.4.0`)

- `P16` (`CODEOWNERS`): `nextest.toml` is now part of `PROTECTED`. Full-mode consumers get it automatically on reinstall (`scripts/install.py`); `--mode minimal` consumers managing their own `CODEOWNERS` must add `nextest.toml <owners>`. Repositories adopting `"fuzz"` in `adoption.checks` must also cover `/<fuzz-dir>/` with `policy.owners` in `CODEOWNERS`.
- `P15` (`issue_comment`): workflows triggered by `on: issue_comment` now require a `workflow` exception in `docs/rust-policy/exceptions.toml`.
- `P06` (`clippy.toml`): `disallowed-methods`/`disallowed-types`/`disallowed-macros` entries must use table form with a non-empty `reason`; an `msrv` key in `clippy.toml` emits a warning when equal to `toolchain.msrv` and fails when divergent.

## 1.3.2 (2026-11-24)

Pin `cargo-deny` to `0.20.2` in `.github/workflows/rust-ci.yml` and `tools/check.sh`, and switch `POLICY_REPO` to `limaronaldo/rust-policy`. Guide stays at `1.3.0`.

## 1.3.1 (2026-11-23)

Patch hardening closing all four residual findings (`R-01`–`R-04`) from the independent `claude-fable-5-2` (`medium`) sign-off review of `1.3.0`. Guide stays at `1.3.0`.

- `P15` (`tools/policy.py`, `R-01`): fail closed on double-quoted backslash-escaped trigger scalars (e.g. `"pull_request_t\u0061rget"`) and YAML aliases (`on: *t`) under `on:`, and extend the backstop trigger scan to the entire workflow when any YAML alias is present.
- `P02` (`tools/policy.py`, `R-02`): enforce lint monotonicity against `--base` for workspace members with their own `[lints]` table (not only the root `Cargo.toml`).
- `P12` (`tools/policy.py`, `R-03`): strip HTML comments in `.github/pull_request_template.md` under `adoption.visibility = "public"` and require an actual `## Human-owned` heading plus `Responsible engineer` and `M34` sign-off fields.
- `P17` (`tools/policy.py`, `R-04`): require an explicit `manifest` exception `scope = "nested:<dir>"` for local non-workspace `Cargo.toml` directories even when referenced by an approved `[patch.*]` entry.
- Self-test suite expanded from 198 to 199 Python tests across six modules (`13 + 88 + 28 + 9 + 28 + 33`).

## 1.3.0 (2026-11-23)

Optional/OSS posture and defense-in-depth upgrades (`P2`) from the independent dual-model council review (`gpt-6.2-sol` + `claude-opus-5-5`). Guide stays at `1.3.0`.

- Public/OSS visibility posture (`tools/policy.py`, `scripts/install.py`, `templates/rust-policy.toml`, `docs/org-settings.md`):
  - Add optional `adoption.visibility = "internal" | "public"` (default `"internal"`, CLI `--visibility public`). When `"public"`, `P12` enforces a `.github/pull_request_template.md` containing a `Human-owned` disclosure section and `P16` warns when CODEOWNERS lacks a catch-all `*` rule even in standalone mode.
- Feature-matrix rustdoc (`tools/check.sh`, `.github/workflows/rust-ci.yml`, `O-07`):
  - Run `cargo doc --workspace --no-deps --locked` across every configured `feature_sets` row in both `check.sh ci` and the reusable `doc` workflow job.
- Post-execution integrity re-hash (`.github/workflows/rust-ci.yml`, `docs/threat-model.md`, `O-05`):
  - Add an `if: ${{ always() }}` step `Re-verify managed files after execution` at the end of every Cargo/consumer-code job (`clippy`, `test`, `doc`, `msrv`, `deny`, `ratchet`, `miri`) to catch tampering of `.rust-policy/` files during build/test execution.
- Conformance & installer hardening (`tools/policy.py`, `scripts/install.py`, `templates/*`, `docs/threat-model.md`, `O-06`, `O-07`, plus v1.2.0 council sign-off fixes `F-01`–`F-09` / `N-01`–`N-07` and `forja` local pilot findings):
  - `P02`: prevent removing or lowering `[workspace.lints]` / `[lints]` levels compared to `--base` without a `lint-config` exception (`F-01`/`N-06`), and canonicalize repeated `--features=` flags in `feature_set_key()` (`F-08`).
  - `P00` / `P11`: forbid `--cfg=miri` and `--cfg=test` in `[build] rustflags`, reject non-canonical `./` segments in `[crates]` paths (`F-05`), reject `[advisories] db-urls` / `db-path` overrides in `deny.toml` (`O-02`), and clear `GIT_*_PATHSPECS` in `git()`.
  - `P15`: harden structural YAML `on:` trigger extraction for unindented `- trigger` sequences, multiline flow lists/maps, anchors/tags, BOM, indented roots, and a non-`jobs:` fail-closed backstop (`F-03`/`N-01`).
  - `P16`: evaluate effective last `*` catch-all ownership (`F-06`), scope root `"."` critical crate checks to exclude unrelated workspace members (`N-05`), and fix `install.py --reviewers` for trailing ownerless `*` lines (`O-06`).
  - `P17`: reject undeclared `required-features` even when `--all-features` is configured (`F-02`) and align `workspace.exclude` exemption matching with Cargo's literal path-prefix semantics (`F-07`).
  - `P19`: count base and head symmetrically (`F-04`/`N-02`), follow git renames (`N-03`), bind `EXC-nnnn` strictly to `ignore = "..."` reason values, and recognize `#[cfg_attr(all(miri, ...), ignore)]`.
  - `P09`: prevent non-`#[cfg(test)]` `mod name;` production modules from being downgraded to test-only by a duplicate `#[cfg(test)] mod name;` (`O-07`).
  - `scripts/install.py`: support `python3 -I scripts/install.py`, recognize `[workspace.lints.rust] unsafe_code = "forbid"` in `source_edits()`, and emit a `CODEOWNERS` reminder in `--mode minimal`.
  - Templates: include `crates.critical` and safe code upholding `unsafe` preconditions in `rust-reviewer` escalation rules and explicit domain-owner sign-off in `pull_request_template.md` (`F-09`/`N-07`).
- Self-test suite expanded from 190 to 198 Python tests across six modules (`13 + 87 + 28 + 9 + 28 + 33`).

## 1.2.0 (2026-11-23)

Human-first LLM/agent governance upgrades (`P1`) from the independent dual-model council review (`gpt-6.2-sol` + `claude-opus-5-5`) against the official `rust-lang/rust` LLM Usage Policy and `rustc-dev-guide` LLM guidance. Guide advances from `1.2.1` to `1.3.0`.

- Guide (`guide/rust-guide.md`, `guide/rules.toml` — version `1.3.0`):
  - Add `M34` ("Soundness-critical code and safety prose verified by a human domain owner", `enforcement = "both"`, `exception = false`).
  - Add Section 15 ("Changes authored with agents and LLMs") and matching review checklist items establishing human-first canonical documentation, full-diff human self-review, meaningful LLM extent/purpose disclosure, soundness authorship boundaries, deterministic `clippy.toml` rules before prompt rules, cross-model advisory review, red-green bug evidence, mechanical rewrites (`M31`) and snapshot inspection discipline.
- Conformance engine (`tools/policy.py`, `P00` to `P19`):
  - `P15`: replace raw substring search for `pull_request_target` / `workflow_run` with a pure-stdlib structural YAML `on:` trigger extractor so mentions inside `run:` scripts or step names no longer trigger false positives.
  - `P16`: support optional `policy.unsafe_owners` and `crates.critical` in `rust-policy.toml` to require domain-owner CODEOWNERS coverage on soundness-critical crates (`M34`); emit a warning in reusable mode when CODEOWNERS has no catch-all `*` rule.
  - `P17`: detect tracked nested `Cargo.toml` files outside the workspace unless registered via a `manifest` exception (`nested:<dir>`).
  - `P19`: prevent per-file growth of non-Miri `#[ignore]` attributes compared to `--base` unless covered by a registered `guide` exception (`rule = "P19"`) cited in `#[ignore = "EXC-nnnn: ..."]`.
- Templates, installer & docs (`templates/*`, `scripts/install.py`, `docs/*`):
  - Upgrade `templates/pull_request_template.md` to a two-layer structure (`Human-owned` section left empty by agents + factual `What and why` / `Verification` sections).
  - Add project-owned `templates/clippy.toml` (`disallowed-methods` / `disallowed-types` starter) installed by `scripts/install.py` in full mode when neither `clippy.toml` nor `.clippy.toml` exists.
  - Update `templates/AGENTS.block.md` (`< 6 KiB`), `templates/CLAUDE.block.md`, `templates/.claude/agents/rust-reviewer.md`, `templates/.codex/agents/rust-reviewer.toml`, `templates/rust-policy.toml`, `templates/exceptions.toml`, `docs/agents.md`, `docs/org-settings.md` and `docs/rollout.md` for `M34`, cross-model advisory review, `needs-human-judgment` minimum verdict on `unsafe`/`SAFETY` diffs, and review-bot isolation rules.
- Self-test suite expanded from 184 to 190 Python tests across six modules (`12 + 84 + 25 + 9 + 27 + 33`).

## 1.1.3 (2026-11-23)

P0 hardening and regression fixes identified by a dual-model independent council review (`gpt-6.2-sol` + `claude-opus-5-5`) over 1.1.2. The guide stays at 1.2.1; no new guide MUST is introduced.

- Runner (`tools/check.sh`):
  - Pass `--no-deps` to per-package `cargo clippy -p "$pkg"` invocations in `run_clippy()` and `run_ratchet()` so `-F unsafe_code` on a safe crate never leaks into a path-dep `unsafe_allowed` workspace crate (`B-01`).
  - Sanitize snapshot runner environment variables (`unset INSTA_FORCE_PASS TRYBUILD UPDATE_EXPECT`, `export INSTA_UPDATE=no`) so local evidence cannot silently bless or force-pass snapshot tests (`O-03`).
- Lexer & conformance (`tools/policy.py`):
  - Recognize inner attributes with whitespace or comments between `#` and `!` (`# ![...]`, `#/**/![...]`) in `ATTR`, `TEST_MOD_OPEN`, `has_crate_lint()`, and `P09` (`B-02`).
  - Run bare `#[ignore]` checks (`P09`) whenever `"test"` or `"clippy"` is adopted, instead of gating them behind `"clippy"` alone (`B-03`).
  - Normalize `feature_sets.args` whitespace (`" ".join(args.split())`) in `validate_profile()` so multiline TOML strings cannot truncate reusable CI matrix rows or split standalone `feature_args` (`B-04`).
  - Split `P17` so manifest graph checks (`[workspace] exclude`, `[patch]`, `[replace]`, non-workspace local path deps in `Cargo.lock`, non-root `build.rs`) run unconditionally even before `"test"` is adopted, while target-level checks run under `"test"` (`B-05`).
  - Prevent removing a zeroed (`total == 0`) ratchet entry in `P18` unless the lint is enabled in `[workspace.lints]`/`[lints]` (or `FORBIDDEN_LINTS` / library `#![warn(missing_docs)]` / explicit `manifest` exception `ratchet:<pkg>:<lint>`) (`B-06`).
  - Protect `[[feature_sets]]` against row removal in `P02` and verify in `P17` that every target with `required-features` is enabled by at least one configured `feature_sets` row (or covered by a `manifest` exception) (`B-07`).
  - Reject `disable_all_formatting = true` in `rustfmt.toml` / `.rustfmt.toml` (`P06`, `O-02`).
- Installer, canary script & threat model (`scripts/install.py`, `scripts/prove_gates.sh`, `docs/threat-model.md`):
  - Fix `KeyError` in `install.py:source_edits()` when reinstalling over a valid profile that omits `[crates]` (`O-01`).
  - Align `prove_gates.sh` (`scenario ignored-test`) with `P09` by testing bare `#[ignore]`, update `docs/threat-model.md` for `#[ignore]` accurately, and document the residual risk of build scripts / proc-macros / tests modifying runner files as the same OS user (`B-03`, `O-05`).
- Self-test suite expanded from 173 to 184 Python tests across six modules (`12 + 79 + 24 + 9 + 27 + 33`).

## 1.1.2 (2026-11-14)

Hardening, lexer/parser accuracy, and regression fixes building on 1.1.1. The guide remains at 1.2.1; no new guide MUST is introduced.

- Lexer & conformance (`tools/policy.py`):
  - Recognize `br#...#` and `cr#...#` raw byte and C string literals so `#![...]` scanner and attribute lexer never confuse string contents with Rust code.
  - Parse attributes containing whitespace around `::`, raw `r#` identifiers, raw-string `reason = r#"..."#`, and sibling `cfg_attr` suppressions after `ignore`.
  - Add `clippy::missing_safety_doc` to `FORBIDDEN_LINTS` so crate-level or inline suppressions cannot silence safety documentation requirements.
  - Fix `P16` `codeowners_regex` so single-segment `*` wildcards no longer match across `/`, distinguishing `*` from `**` or directory rules.
  - Run `check_references` (`docs/rust-policy/ratchet.toml` and `.cargo/config.toml`) unconditionally in `P10` even when conformance targets no changed packages.
  - Enforce `P04` standalone `[lints]` validation across workspace members and decouple `check_profiles` (`M27`) from unrelated workspace lint tables.
  - Extend `P17` manifest checks to inspect implicit `src/main.rs` binary targets, `dylib` `doctest = false` settings, and `[patch]` / `[replace]` overrides unless registered as `manifest` exceptions.
  - Harden ratchet configuration validation against booleans mistaken for counts and require `build-finished` marker integrity on compiler JSON output.
  - Require strict `.cargo/config.toml` allowlisting (`P05` removes `"source"` and bans `target.*.rustflags` / `target.*.rustdocflags`) and reject empty/mismatched `branches:` in `.github/workflows/rust-policy.yml` (`P15`).
  - Report malformed TOML syntax and non-table profile sections across policy/config files as structured `P00`–`P11` findings instead of Python tracebacks.
  - Extend `P12` to scan nested `AGENTS.override.md` files recursively and validate `opencode.json` JSON syntax and `rust-policy.toml` instruction registration, and scan `.cargo/config` in `P10`.
  - Tighten `exceptions.toml` validation (`P10`) for rule-to-kind binding (`P05`/`P15`/`P17`), strict `lint` field rules (rejecting blank/padded lints), pure TOML `date` validation (rejecting datetimes), duplicate-ID invalidation, and support for `kind = "manifest"` (`P17`) in `templates/exceptions.toml`.
- Runner & reusable CI (`tools/check.sh`, `.github/workflows/rust-ci.yml`):
  - Sanitize compiler, wrapper, linker, runner, alias, and dev/test profile environment variables and export `LC_ALL=C` while preserving `CARGO_TARGET_DIR`.
  - Pass `-F clippy::missing_safety_doc` explicitly to per-package Clippy invocations.
  - Scope external `dep/feat` feature flags to each declaring workspace package while preserving multi-aliases and forwarding unknown dependencies for Cargo diagnostics.
  - Fix `ratchet -- --update` and `ratchet -- --init` CLI parsing and preserve single-feature-set safety guarantees.
  - Include `hashFiles('rust-policy.toml')` in `Swatinem/rust-cache` cache keys.
- Installer, admin scripts & templates (`scripts/*`, `templates/*`, `docs/rollout.md`):
  - Scope `detect()` strictly to each workspace member's own directory, include `"dylib"` targets in source edits, reuse `policy.lex()` / `ATTR` / `attr_end()` in `insert_inner_attr()`, record only actually installed files in `lock.toml` with warnings for stale optional files, preserve minimal-mode `opencode.json` symlink safety, and guard against malformed `adoption` tables.
  - Fix `prove_edit.py` UTF-8 safe JSON escape translation and harden `prove_gates.sh` multi-header HTTP status parsing, `@org/slug` CODEOWNERS normalization, and `statusCheckRollup` polling.
  - Exit with status `64` on unknown flags in `release.py`; update `templates/AGENTS.block.md` (`clippy::missing_safety_doc`), `templates/exceptions.toml` (`manifest` / `P17` + scope comment), and `docs/rollout.md` (`v1.1.2`, `--component miri,rust-src`, and the four CLI-forbidden lints); isolate Git identity and clean temporary Cargo target directories in self-tests.
- Verification suite expanded from 141 to 173 Python tests across six modules (`12 + 72 + 23 + 9 + 25 + 32`).

## 1.1.1 (2026-10-31)

Correctness and enforcement fixes identified by an independent review of the supplied 1.1.0 kit.
The guide stays at 1.2.1; no new guide MUST is introduced.

- Standalone GitHub Actions supports its declared local-lock trust model. `check.sh ci` requires
  `--base REF`; conformance runs first, unavailable supplied bases fail, and rollback comparisons
  reject malformed baseline policy instead of silently skipping it.
- Reusable CI selects immutable event base revisions, and ratchet/Miri coverage follows every
  configured feature row. Clippy allowances are scoped to each package; workspace feature names
  are resolved for the package and its workspace dependency closure.
- Ratchet allowances cannot move between files. Failed compilation/metadata and worsening counts
  cannot update the baseline. Automatic `--init`/`--update` is limited to single-row profiles;
  multi-row baseline changes require reviewed evidence from every row.
- Exception approval binds the lint to the same entry's scope, workspace lint configuration needs
  global scope, Miri exemptions require a guide M17 entry, and future-dated exceptions are rejected.
- Custom test paths no longer classify their production siblings as test-only. Per-package dev/test
  overrides cannot disable overflow checks or debug assertions without the exact exception.
- Installer validates all planned writes before applying them, rejects redirected destinations,
  preserves shebang/BOM and existing profiles, validates creation arguments, and no longer writes
  a zero workflow pin. Minimal adoption preserves untouched instruction-file symlinks.
- Ruleset updates paginate repository-owned results and refuse duplicates. Permission probes
  distinguish expected denials from inconclusive errors, use a disabled ruleset payload, and isolate
  the agent's Git HTTPS credentials from an owner's SSH or credential-helper configuration.
- MSRV resolves to the exact declared minimum patch. Toolchain checks capture rustc output before
  matching it, preventing SIGPIPE under pipefail from falsely reporting an installed compiler missing.
- The FFI example now executes five contract cases under ordinary tests and Miri.
- Self-test CI installs cargo-deny explicitly. Agent templates follow staged adoption and report
  commit/diff evidence honestly. Example, release digests, rollout and review report are refreshed.
- Added installer, shell-orchestration, policy and administration regressions. Exact verification
  results and the remaining live-GitHub boundary are recorded in the included review report.

## 1.1.0 (2026-10-31)

Adoption in stages, for repositories that already have their own CI and agent harness.

- `adoption.checks` in `rust-policy.toml`: the gate enforces only the adopted checks; the list may
  only grow (P02). `adoption.ci = "standalone"` runs everything through `check.sh ci` from the
  repository's own CI; `adoption.agents = "external"` leaves `AGENTS.md` and `CLAUDE.md` alone and
  ships `docs/rust-policy/AGENTS.rust.md`. `install.py --mode minimal` sets both and writes only
  new files.
- Ratchet (P18): `docs/rust-policy/ratchet.toml` counts a lint per file with `--force-warn`, so a
  source `#[allow]` cannot hide one; counts only go down, each ratchet cites an exception, and a
  `missing_docs` ratchet satisfies P08 while a documentation backlog is paid down.
- `crates.miri_exempt`, with an M17 exception naming the alternative check, for unsafe code Miri
  cannot run (system calls, C libraries).
- P16 now evaluates the effective CODEOWNERS (last matching line) for every file of the policy
  surface, so a project keeps its own CODEOWNERS layout; no managed block is required.
- P17 accepts `autobins = false` and friends when every conventional file is declared as a target,
  and `harness = false` on benches. `#[ignore = "reason"]` is accepted; a bare `#[ignore]` is not.

## 1.0.0 (2026-10-30)

First release, designed by a three-model council (Claude Fable 5.1, Claude Sonnet 5.5, GPT-5.6-Sol).

- Guide 1.2.1: stable MUST ids M01 to M33; corrected two lint statements after testing on Rust 1.97
  (`allow_attributes_without_reason` covers `#[expect]`; an unknown lint in Cargo `[lints]` does not
  fail `-D warnings`).
- Reusable workflow with plan, conformance, fmt, clippy, test, doc, msrv, deny, miri and gate; every
  job verifies the vendored tools against sums embedded in the pinned workflow.
- `check.sh` shared by CI, humans and agents; `policy.py` with conformance checks P00 to P17.
- Installer, release script, ruleset files and apply script, live experiment script (not yet run).
- Agent instructions for Codex, Claude Code and OpenCode, plus a reviewer agent for Claude Code and
  Codex.
- Hardened after the council's round 2 review: P17 (workspace membership, test and doctest opt-outs,
  build script path), exceptions bound to lint and scope, item-level lint groups, `#[ignore]` and
  module-wide `rustfmt::skip`, `-F unsafe_code` outside `unsafe_allowed`, color-independent log
  checks, `cargo deny --workspace --all-features`, Miri per feature set, nested Clippy, rustfmt and
  Cargo configuration, CODEOWNERS self-protection and `policy.owners`, the caller pinned to
  `mbras/rust-policy`, an audited `[build] rustflags` allowlist, and installer fixes.
