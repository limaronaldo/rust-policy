#!/usr/bin/env bash
# rust-policy check runner. Managed file: CI verifies its sha256 before running it.
# Developers, agents and CI run the same commands:
#   .rust-policy/check.sh fast           fmt, clippy, test, doc, conformance
#   .rust-policy/check.sh full           fast plus msrv and deny
#   .rust-policy/check.sh ci --base REF  conformance against REF, then every adopted feature set
#   .rust-policy/check.sh STEP [-- ARGS] one step: fmt clippy test doc msrv deny miri fuzz ratchet conformance
# ARGS are feature flags (--no-default-features, --all-features, --features=a,b) for clippy, test,
# doc, msrv, miri and ratchet, or `<dir> <target>` for fuzz. `ratchet --update` lowers the counts in
# docs/rust-policy/ratchet.toml; `ratchet --init` fills a new entry with today's counts.
set -euo pipefail

cd "$(dirname "$0")/.."
ROOT="$(pwd)"
POLICY=(python3 -I "$ROOT/.rust-policy/policy.py")
if ! python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then
  echo "rust-policy: python3 3.11 or newer is required (tomllib)" >&2
  exit 64
fi

usage() { sed -n '2,10p' "$0" >&2; exit 64; }
[ $# -ge 1 ] || usage
cmd="$1"; shift
explicit_features=false
if [ "${1:-}" = "--" ]; then explicit_features=true; shift; fi
extra=("$@")
base_args=()
case "$cmd" in
  ci|conformance)
    if [ "$#" -eq 2 ] && [ "$1" = --base ] && [ -n "$2" ]; then
      base_args=(--base "$2")
    elif [ "$#" -ne 0 ]; then
      usage
    elif [ "$cmd" = ci ]; then
      echo "rust-policy: ci requires --base REF" >&2
      exit 64
    fi
    extra=() ;;
  fast|full|fmt|deny) [ "$#" -eq 0 ] || usage ;;
  clippy|test|doc|msrv|miri|fuzz|ratchet) ;;
  *) usage ;;
esac

# Flags from the environment replace every rustflags entry in .cargo/config.toml, so the change
# under test cannot cap or lower lints through Cargo configuration (conformance P05 also refuses it).
# The only extra flags are the audited ones in rust-policy.toml [build] rustflags.
unset -v CARGO_ENCODED_RUSTFLAGS CARGO_ENCODED_RUSTDOCFLAGS \
  CARGO_BUILD_RUSTFLAGS CARGO_BUILD_RUSTDOCFLAGS CARGO_BUILD_WARNINGS \
  CARGO_RESOLVER_INCOMPATIBLE_PUBLISH_AGE CLIPPY_CONF_DIR RUSTFMT \
  RUSTC RUSTDOC RUSTC_WRAPPER RUSTC_WORKSPACE_WRAPPER RUSTC_BOOTSTRAP \
  CARGO_BUILD_RUSTC CARGO_BUILD_RUSTDOC CARGO_BUILD_RUSTC_WRAPPER CARGO_BUILD_RUSTC_WORKSPACE_WRAPPER
while IFS= read -r _rp_var; do
  case "$_rp_var" in
    CARGO_TARGET_*_RUSTFLAGS|CARGO_TARGET_*_RUSTDOCFLAGS|CARGO_TARGET_*_RUNNER|CARGO_TARGET_*_LINKER|CARGO_ALIAS_*|CARGO_PROFILE_DEV_OVERFLOW_CHECKS|CARGO_PROFILE_DEV_DEBUG_ASSERTIONS|CARGO_PROFILE_TEST_OVERFLOW_CHECKS|CARGO_PROFILE_TEST_DEBUG_ASSERTIONS)
      unset -v "$_rp_var" ;;
  esac
done < <(compgen -v CARGO_ || true)
while IFS= read -r _rp_var; do
  unset -v "$_rp_var"
done < <(compgen -v NEXTEST_ || true)
while IFS= read -r _rp_var; do
  unset -v "$_rp_var"
done < <(compgen -v PROPTEST_ || true)
unset -v _rp_var
RUSTFLAGS="$("${POLICY[@]}" get rustflags)" || exit 1
WS_DIR="$("${POLICY[@]}" get workspace_dir)" || exit 1
export RUSTFLAGS RUSTDOCFLAGS=""
# The log checks below read plain text; colored output and non-C locales would hide what they look for.
export CARGO_TERM_COLOR=never LC_ALL=C
# Snapshot and property-test runners must not silently bless or weaken local/PR evidence.
unset -v INSTA_FORCE_PASS TRYBUILD TRYCMD UPDATE_EXPECT SNAPSHOTS
export INSTA_UPDATE=no
if [ "${RUST_POLICY_CI_SCHEDULE:-0}" = "1" ] && [ "${GITHUB_ACTIONS:-}" = "true" ] && [ "${GITHUB_EVENT_NAME:-}" = "schedule" ]; then
  export PROPTEST_CASES=20000
fi
cd "$ROOT/$WS_DIR"

note() { printf 'rust-policy: %s\n' "$*" >&2; }

readonly MIRI_MIN_NIGHTLY="nightly-2026-09-22"   # must equal policy.MIRI_MIN_NIGHTLY (tested)

miri_nightly_ok() {   # $1 = toolchain name; status 0 only if well-formed, real date, >= floor
  local y m d dim floor
  [[ "$1" =~ ^nightly-([0123456789]{4})-([0123456789]{2})-([0123456789]{2})$ ]] || return 1
  y=$((10#${BASH_REMATCH[1]})); m=$((10#${BASH_REMATCH[2]})); d=$((10#${BASH_REMATCH[3]}))
  case "$m" in
    1|3|5|7|8|10|12) dim=31 ;; 4|6|9|11) dim=30 ;;
    2) if (( (y % 4 == 0 && y % 100 != 0) || y % 400 == 0 )); then dim=29; else dim=28; fi ;;
    *) return 1 ;;
  esac
  (( d >= 1 && d <= dim )) || return 1
  floor="${MIRI_MIN_NIGHTLY#nightly-}"; floor="${floor//-/}"
  (( y * 10000 + m * 100 + d >= 10#$floor ))
}

profile() { "${POLICY[@]}" get "$1"; }

# fmt, clippy, test and doc must run on the recorded toolchain (rust-policy.toml toolchain.stable).
assert_toolchain() {
  local want got
  want="$(profile toolchain)" || return 1
  got="$(rustc -vV | sed -n 's/^release: //p')" || return 1
  if [ "$got" != "$want" ]; then
    note "rustc is $got but rust-policy.toml records $want (rust-toolchain.toml selects it; CI sets RUSTUP_TOOLCHAIN)"
    return 1
  fi
}

run_fmt() {
  assert_toolchain || return 1
  local err status=0
  err="$(mktemp)" || return 1
  cargo fmt --all -- --check 2>"$err" || status=$?
  cat "$err" >&2
  # Stable rustfmt only warns about nightly-only options and still exits 0.
  if grep -q "Warning: can't set" "$err"; then
    note "rustfmt ignored options this toolchain cannot apply; remove them from rustfmt.toml"
    status=1
  fi
  rm -f "$err"
  return "$status"
}

# Cargo resolves unqualified --features names against the selected workspace members. Each
# package Clippy/Miri invocation must retain the workspace feature meaning after selection.
# Capture both metadata and the Python result before iterating: process substitution hides failures.
load_workspace() {
  local metadata selection line first=true
  metadata="$(cargo metadata --no-deps --format-version 1 --locked)" || return 1
  selection="$(printf '%s' "$metadata" | python3 -I -c '
import json, sys
m = json.load(sys.stdin)
members = set(m["workspace_members"])
packages = [p for p in m["packages"] if p["id"] in members]
if not packages:
    raise ValueError("workspace contains no packages")
print(" ".join(p["name"] for p in packages))
normalized = []
for arg in sys.argv[1:]:
    if arg.startswith("--features="):
        result = []
        for feature in arg.split("=", 1)[1].split(","):
            names = [p["name"] + "/" + feature for p in packages if feature in p["features"]]
            result.extend(names if "/" not in feature and names else [feature])
        normalized.append("--features=" + ",".join(result))
    elif arg in ("--all-features", "--no-default-features"):
        normalized.append(arg)
        if arg == "--all-features":
            features = [p["name"] + "/" + f for p in packages for f in p["features"]]
            if features:
                normalized.append("--features=" + ",".join(features))
    else:
        raise ValueError("only feature flags are accepted: " + arg)
by_name = {p["name"]: p for p in packages}
all_known_deps = set(by_name)
for p in packages:
    for d in p.get("dependencies", []):
        all_known_deps.add(d["name"])
        all_known_deps.add(d.get("rename") or d["name"])
for package in packages:
    # Cargo can address the selected package and its direct dependency aliases only.
    # Transitive feature requirements must be forwarded through project-defined features.
    direct_names = set()
    by_pkg_name = {}
    for d in package.get("dependencies", []):
        alias = d.get("rename") or d["name"]
        direct_names.add(alias)
        aliases = by_pkg_name.setdefault(d["name"], [])
        if alias not in aliases:
            aliases.append(alias)
    args = []
    for arg in normalized:
        if arg.startswith("--features="):
            features = []
            for f in arg.split("=", 1)[1].split(","):
                if "/" not in f:
                    features.append(f)
                else:
                    prefix, rest = f.split("/", 1)
                    dep_key = prefix.rstrip("?")
                    qmark = "?" if prefix.endswith("?") else ""
                    if dep_key == package["name"]:
                        features.append(f)
                    elif dep_key in by_pkg_name:
                        features.extend(f"{a}{qmark}/{rest}" for a in by_pkg_name[dep_key])
                    elif dep_key in direct_names or dep_key not in all_known_deps:
                        features.append(f)
            features = list(dict.fromkeys(features))
            if features:
                args.append("--features=" + ",".join(features))
        else:
            args.append(arg)
    print(package["name"], " ".join(args))
' ${extra[@]+"${extra[@]}"})" || return 1
  workspace_packages=()
  workspace_feature_rows=()
  while IFS= read -r line; do
    if [ "$first" = true ]; then
      read -r -a workspace_packages <<<"$line"
      first=false
    else
      workspace_feature_rows+=("$line")
    fi
  done <<<"$selection"
}

select_package_features() {
  local row package="$1"
  qualified_extra=()
  for row in ${workspace_feature_rows[@]+"${workspace_feature_rows[@]}"}; do
    if [ "${row%% *}" = "$package" ]; then
      read -r -a qualified_extra <<<"${row#* }"
      return 0
    fi
  done
  note "package $package is not a workspace member"
  return 1
}

run_clippy() {
  assert_toolchain || return 1
  load_workspace || return 1
  local log status=0 pkg flags unsafe_text ratchet_pkgs rp rtok has_rustc_ratchet=0
  local ratchet_pkg_list=() ratcheted=() lints=() build_env=()
  unsafe_text="$(profile unsafe_args)" || return 1
  ratchet_pkgs="$(profile ratchet_packages)" || return 1
  read -r -a ratchet_pkg_list <<<"$ratchet_pkgs"
  for rp in ${ratchet_pkg_list[@]+"${ratchet_pkg_list[@]}"}; do
    flags="$(profile "ratchet_allow:$rp")" || return 1
    read -r -a ratcheted <<<"$flags"
    for rtok in ${ratcheted[@]+"${ratcheted[@]}"}; do
      if [ "$rtok" != "-A" ] && [[ "$rtok" != clippy::* ]]; then
        has_rustc_ratchet=1
        break 2
      fi
    done
  done
  # CARGO_BUILD_WARNINGS=deny fails on warnings from local path-dependency units that do not
  # receive another package's -A ratchet flags; omit it while a rustc-level ratchet is active.
  [ "$has_rustc_ratchet" -eq 0 ] && build_env=(env CARGO_BUILD_WARNINGS=deny)
  log="$(mktemp)" || return 1
  # Apply ratchet allowances only to their package. An exception in one library cannot
  # remove -D warnings from another library. All-unsafe workspaces need no empty safe run.
  for pkg in ${workspace_packages[@]+"${workspace_packages[@]}"}; do
    select_package_features "$pkg" || { rm -f "$log"; return 1; }
    flags="$(profile "ratchet_allow:$pkg")" || { rm -f "$log"; return 1; }
    read -r -a ratcheted <<<"$flags"
    lints=(-D warnings -F unsafe_op_in_unsafe_fn -F clippy::undocumented_unsafe_blocks
      -F clippy::missing_safety_doc -F clippy::allow_attributes_without_reason ${ratcheted[@]+"${ratcheted[@]}"})
    case " $unsafe_text " in
      *" -p $pkg "*) ;;
      *) lints+=(-F unsafe_code) ;;
    esac
    ${build_env[@]+"${build_env[@]}"} cargo clippy -p "$pkg" --all-targets --no-deps --locked ${qualified_extra[@]+"${qualified_extra[@]}"} \
      -- ${lints[@]+"${lints[@]}"} 2>&1 | tee -a "$log" || status=$?
  done
  # Cargo [lints] can emit E0602 without failing -D warnings.
  if grep -Eq '^(warning|error)(\[E0602\])?: unknown lint' "$log"; then
    note "a lint name is unknown to this toolchain; fix the name in Cargo.toml or the attribute"
    status=1
  fi
  rm -f "$log"
  return "$status"
}

validate_feature_args() {
  local arg
  for arg in ${extra[@]+"${extra[@]}"}; do
    if [[ ! "$arg" =~ ^(--no-default-features|--all-features|--features=[A-Za-z0-9_+./:,-]+)$ ]]; then
      note "only feature flags (--no-default-features, --all-features, --features=...) are accepted: $arg"
      return 1
    fi
  done
}

run_test() {
  assert_toolchain || return 1
  validate_feature_args || return 1
  local log status=0 runner nx_profile="" nx_args=()
  runner="$(profile test_runner)" || return 1
  log="$(mktemp)" || return 1
  if [ "$runner" = "nextest" ]; then
    if ! cargo nextest --version >/dev/null 2>&1; then
      note "cargo-nextest is not installed (cargo install --locked cargo-nextest@0.9.152)"
      rm -f "$log"
      return 1
    fi
    if [ "${RUST_POLICY_CI_SCHEDULE:-0}" = "1" ] && [ "${GITHUB_ACTIONS:-}" = "true" ] && [ "${GITHUB_EVENT_NAME:-}" = "schedule" ]; then
      nx_profile="$(profile nextest_nightly_profile)" || { rm -f "$log"; return 1; }
      [ -n "$nx_profile" ] || nx_profile="$(profile nextest_ci_profile)" || { rm -f "$log"; return 1; }
    else
      nx_profile="$(profile nextest_ci_profile)" || { rm -f "$log"; return 1; }
    fi
    [ -n "$nx_profile" ] && nx_args=(--profile "$nx_profile")
    cargo nextest run --workspace --locked ${nx_args[@]+"${nx_args[@]}"} ${extra[@]+"${extra[@]}"} || status=$?
    local has_doc="true" meta_json
    if meta_json="$(cargo metadata --no-deps --format-version 1 --locked 2>/dev/null)"; then
      has_doc="$(printf '%s' "$meta_json" | python3 -I -c '
import json, sys
m = json.load(sys.stdin)
members = set(m.get("workspace_members", []))
pkgs = [p for p in m.get("packages", []) if p["id"] in members]
if not pkgs or not any("targets" in p for p in pkgs):
    print("true")
else:
    ok = any(set(t.get("kind", [])) & {"lib", "rlib", "proc-macro"} for p in pkgs for t in p.get("targets", []))
    print("true" if ok else "false")
')" || has_doc="true"
    fi
    if [ "$has_doc" = "true" ]; then
      cargo test --workspace --doc --locked ${extra[@]+"${extra[@]}"} 2>&1 | tee "$log" || status=$?
    else
      note "workspace has no library targets; skipping doctest pass"
    fi
  else
    cargo test --workspace --locked ${extra[@]+"${extra[@]}"} 2>&1 | tee "$log" || status=$?
  fi
  # Doctest lines look like: "test src/lib.rs - parse (line 12) ... ignored" (M26: use no_run instead).
  if grep -Eq '^test .+ \(line [0-9]+\)( - compile)? \.\.\. ignored' "$log"; then
    note "ignored doctests give no evidence; use no_run for examples that need an external environment"
    status=1
  fi
  rm -f "$log"
  return "$status"
}

run_doc() {
  assert_toolchain || return 1
  validate_feature_args || return 1
  RUSTDOCFLAGS="-D warnings" cargo doc --workspace --no-deps --locked ${extra[@]+"${extra[@]}"}
}

run_msrv() {
  validate_feature_args || return 1
  local v pattern verbose
  v="${MSRV:-$(profile msrv)}" || return 1
  # A two-component rust-version names the first patch, not rustup latest patch.
  [[ "$v" =~ ^[0-9]+\.[0-9]+$ ]] && v="$v.0"
  pattern="^release: ${v//./\\.}$"
  if ! verbose="$(rustc "+$v" -vV)" || ! grep -Eq "$pattern" <<<"$verbose"; then
    note "the MSRV toolchain $v is not installed or not selected (rustup toolchain install $v)"
    return 1
  fi
  # A build check: lints and their names are the stable toolchain's job.
  cargo "+$v" check --workspace --locked ${extra[@]+"${extra[@]}"}
}

run_deny() {
  local deny_cfg="" deny_help=""
  if ! command -v cargo-deny >/dev/null; then
    note "cargo-deny is not installed (cargo install --locked cargo-deny@0.20.2)"
    return 1
  fi
  if [ -f "$ROOT/$WS_DIR/deny.toml" ]; then
    deny_cfg="$ROOT/$WS_DIR/deny.toml"
  elif [ -f "$ROOT/deny.toml" ]; then
    deny_cfg="$ROOT/deny.toml"
  fi
  # --workspace: every member is a graph root; --all-features: optional dependencies count too.
  # cargo-deny 0.20+ moved --config to a top-level flag before `check`; <=0.19 takes it after `check`.
  if [ -n "$deny_cfg" ]; then
    deny_help="$(cargo deny --help 2>/dev/null || true)"
    if grep -Fq -- '--config' <<<"$deny_help"; then
      cargo deny --config "$deny_cfg" --workspace --all-features --locked check
    else
      cargo deny --workspace --all-features --locked check --config "$deny_cfg"
    fi
  else
    cargo deny --workspace --all-features --locked check
  fi
}

run_miri() {
  local n pkgs=() selected pkg status=0 verbose miri_flags miri_cases=16
  selected="$(profile miri_args)" || return 1
  read -r -a pkgs <<<"$selected"
  if [ ${#pkgs[@]} -eq 0 ]; then
    note "no eligible crate is listed for Miri, so Miri has nothing to run"
    return 0
  fi
  if [ -n "${NIGHTLY:-}" ]; then n="$NIGHTLY"; else n="$(profile nightly)" || return 1; fi
  if ! miri_nightly_ok "$n"; then
    note "Miri requires a pinned nightly-YYYY-MM-DD on or after $MIRI_MIN_NIGHTLY (Miri cache secret-leak advisory, https://blog.rust-lang.org/2026/09/21/github-actions-leaking-secrets-when-miri-output-is-cached/); got '${n}'"
    return 1
  fi
  if ! verbose="$(rustc "+$n" -vV)" || ! grep -Eq '^release: .*nightly' <<<"$verbose"; then
    note "the pinned nightly $n is not installed (rustup toolchain install $n --component miri,rust-src)"
    return 1
  fi
  load_workspace || return 1
  if [ "${MIRI_TREE_BORROWS:-0}" = "1" ]; then
    miri_cases=64
  fi
  miri_flags="-Zmiri-env-forward=PROPTEST_DISABLE_FAILURE_PERSISTENCE -Zmiri-env-forward=PROPTEST_CASES"
  cargo "+$n" miri setup || return 1
  # Tests Miri cannot run use #[cfg_attr(miri, ignore = "reason")].
  for pkg in ${pkgs[@]+"${pkgs[@]}"}; do
    [ "$pkg" = -p ] && continue
    select_package_features "$pkg" || return 1
    PROPTEST_DISABLE_FAILURE_PERSISTENCE=true PROPTEST_CASES="$miri_cases" MIRIFLAGS="$miri_flags" \
      cargo "+$n" miri test --locked -p "$pkg" ${qualified_extra[@]+"${qualified_extra[@]}"} || status=$?
    if [ "${MIRI_TREE_BORROWS:-0}" = "1" ]; then
      PROPTEST_DISABLE_FAILURE_PERSISTENCE=true PROPTEST_CASES="$miri_cases" \
        MIRIFLAGS="$miri_flags -Zmiri-tree-borrows -Zmiri-strict-provenance" \
        cargo "+$n" miri test --locked -p "$pkg" ${qualified_extra[@]+"${qualified_extra[@]}"} || status=$?
    fi
  done
  return "$status"
}

run_fuzz() {
  local n verbose triple sanitizer seconds is_schedule=false targets_text line fdir ftarget status=0
  local pairs=() san_args=() corpus_dir run_rc
  if [ ${#extra[@]} -eq 2 ]; then
    pairs=("${extra[0]} ${extra[1]}")
  elif [ ${#extra[@]} -eq 0 ]; then
    targets_text="$(profile fuzz_targets)" || return 1
    while IFS= read -r line; do
      [ -n "$line" ] && pairs+=("$line")
    done <<<"$targets_text"
    if [ ${#pairs[@]} -eq 0 ]; then
      note "no fuzz targets configured, so fuzz has nothing to run"
      return 0
    fi
  else
    note 'fuzz accepts either no arguments or <dir> <target>'
    return 64
  fi
  n="${NIGHTLY:-$(profile nightly)}" || return 1
  if [ -z "$n" ] || ! verbose="$(rustc "+$n" -vV)" || ! grep -Eq '^release: .*nightly' <<<"$verbose"; then
    note "the pinned nightly $n is not installed (rustup toolchain install $n)"
    return 1
  fi
  if ! RUSTUP_TOOLCHAIN="$n" cargo fuzz --version >/dev/null 2>&1; then
    note "cargo-fuzz is not installed (cargo install --locked cargo-fuzz@0.13.2)"
    return 1
  fi
  triple="${FUZZ_TARGET_TRIPLE:-$(sed -n 's/^host: //p' <<<"$verbose")}"
  [ -n "$triple" ] || triple="x86_64-unknown-linux-gnu"
  sanitizer="$(profile fuzz_sanitizer)" || return 1
  seconds="$(profile fuzz_nightly_seconds)" || return 1
  [ "$sanitizer" = "none" ] && san_args=(--sanitizer none)
  if [ "${RUST_POLICY_CI_SCHEDULE:-0}" = "1" ] && [ "${GITHUB_ACTIONS:-}" = "true" ] && [ "${GITHUB_EVENT_NAME:-}" = "schedule" ]; then
    is_schedule=true
  fi
  for line in "${pairs[@]}"; do
    fdir="${line%% *}"
    ftarget="${line#* }"
    case "$fdir" in
      ""|/*|..|../*|*/..|*/../*)
        note "invalid fuzz directory: $fdir"
        status=1
        continue ;;
    esac
    case "$ftarget" in
      ""|-*)
        note "invalid fuzz target name: $ftarget"
        status=1
        continue ;;
    esac
    if [ ! -f "$ROOT/$fdir/Cargo.toml" ]; then
      note "fuzz target manifest missing: $fdir/Cargo.toml ($ftarget)"
      status=1
      continue
    fi
    if ! RUSTUP_TOOLCHAIN="$n" cargo fetch --locked --manifest-path "$ROOT/$fdir/Cargo.toml"; then
      note "fuzz lockfile check failed for $fdir/Cargo.toml"
      status=1
      continue
    fi
    corpus_dir="$ROOT/$fdir/corpus/$ftarget"
    mkdir -p "$corpus_dir"
    if [ "$is_schedule" = true ]; then
      run_rc=0
      RUSTUP_TOOLCHAIN="$n" cargo fuzz run \
        --fuzz-dir "$ROOT/$fdir" \
        --target "$triple" \
        ${san_args[@]+"${san_args[@]}"} \
        "$ftarget" -- \
        -max_total_time="$seconds" \
        -rss_limit_mb=4096 || run_rc=$?
      if [ "$run_rc" -ne 0 ]; then
        status="$run_rc"
      elif [ -n "$(ls -A "$corpus_dir")" ]; then
        RUSTUP_TOOLCHAIN="$n" cargo fuzz cmin \
          --fuzz-dir "$ROOT/$fdir" \
          --target "$triple" \
          ${san_args[@]+"${san_args[@]}"} \
          "$ftarget" || status=$?
      fi
    else
      if [ -z "$(ls -A "$corpus_dir")" ]; then
        note "warning: fuzz corpus $fdir/corpus/$ftarget is empty; commit seed inputs or run nightly fuzzing"
      fi
      RUSTUP_TOOLCHAIN="$n" cargo fuzz run \
        --fuzz-dir "$ROOT/$fdir" \
        --target "$triple" \
        ${san_args[@]+"${san_args[@]}"} \
        "$ftarget" -- -runs=0 || status=$?
    fi
  done
  return "$status"
}

run_conformance() { "${POLICY[@]}" check ${base_args[@]+"${base_args[@]}"}; }

run_ratchet() {
  assert_toolchain || return 1
  local json status=0 update="" packages pkg flags sets args_text lints=() saved_extra=(${extra[@]+"${extra[@]}"})
  packages="$(profile ratchet_packages)" || return 1
  [ -n "$packages" ] || { note "no ratcheted lints; nothing to count"; return 0; }
  if [ ${#extra[@]} -gt 0 ] && { [ "${extra[0]}" = "--update" ] || [ "${extra[0]}" = "--init" ]; }; then
    update="${extra[0]}"
    extra=("${extra[@]:1}")
  fi
  sets="$(profile feature_args)" || { extra=(${saved_extra[@]+"${saved_extra[@]}"}); return 1; }
  if [ -n "$update" ]; then
    if [[ "$sets" == *$'\n'* ]]; then
      note "ratchet $update requires a single configured feature set; a partial matrix cannot lower the baseline"
      extra=(${saved_extra[@]+"${saved_extra[@]}"})
      return 1
    fi
    if [ ${#extra[@]} -ne 0 ]; then
      note "ratchet $update uses the configured feature set and does not accept extra flags: ${extra[*]}"
      extra=(${saved_extra[@]+"${saved_extra[@]}"})
      return 1
    fi
    args_text="$sets"
    [ "$args_text" = - ] && args_text=""
    read -r -a extra <<<"$args_text"
  elif [ ${#extra[@]} -eq 0 ] && [ "$explicit_features" != true ]; then
    args_text="${sets%%$'\n'*}"
    [ "$args_text" = - ] && args_text=""
    read -r -a extra <<<"$args_text"
  fi
  load_workspace || { extra=(${saved_extra[@]+"${saved_extra[@]}"}); return 1; }
  json="$(mktemp)" || { extra=(${saved_extra[@]+"${saved_extra[@]}"}); return 1; }
  # A validated plan is the source of both package selection and lint names.
  for pkg in $packages; do
    select_package_features "$pkg" || { status=1; break; }
    flags="$(profile "ratchet_allow:$pkg")" || { status=1; break; }
    read -r -a lints <<<"${flags//-A /--force-warn }"
    cargo clippy -p "$pkg" --all-targets --no-deps --locked ${qualified_extra[@]+"${qualified_extra[@]}"} --message-format=json \
      -- ${lints[@]+"${lints[@]}"} >>"$json" || { status=$?; break; }
  done
  # A failed compiler produced incomplete evidence. Never compare, initialize or lower it.
  if [ "$status" -eq 0 ]; then
    "${POLICY[@]}" ratchet "$json" ${update:+"$update"} || status=$?
  fi
  rm -f "$json"
  extra=(${saved_extra[@]+"${saved_extra[@]}"})
  return "$status"
}

# The standalone pipeline: what the reusable workflow runs, in one process, for adoption.ci = standalone.
run_ci() {
  local failed=() step sets=() set_args run feature_text
  note "== conformance"
  run_conformance || return 1
  feature_text="$(profile feature_args)" || return 1
  while IFS= read -r set_args; do sets+=("$set_args"); done <<<"$feature_text"
  for step in fmt clippy test doc msrv deny miri fuzz ratchet; do
    run="$(profile "run_$step")" || return 1
    [ "$run" = true ] || { note "== $step (not adopted yet)"; continue; }
    case "$step" in
      clippy|test|doc|msrv|miri|ratchet)
        for set_args in ${sets[@]+"${sets[@]}"}; do
          [ "$set_args" = - ] && set_args=""
          note "== $step $set_args"
          read -r -a extra <<<"$set_args"
          explicit_features=true
          "run_$step" || failed+=("$step $set_args")
        done ;;
      *)
        note "== $step"
        extra=()
        "run_$step" || failed+=("$step") ;;
    esac
  done
  if [ ${#failed[@]} -gt 0 ]; then
    note "FAILED: ${failed[*]}"
    return 1
  fi
  note "all adopted checks passed"
}

run_steps() {
  local failed=() step adopted
  # Validate policy before any cargo command, even when this function runs in a conditional.
  note "== conformance"
  run_conformance || return 1
  for step in "$@"; do
    note "== $step"
    "run_$step" || failed+=("$step")
  done
  adopted="$(profile run_ratchet)" || return 1
  if [ "$adopted" = true ]; then
    # Ratchet allowances in Clippy are valid only with the corresponding countercheck.
    note "== ratchet"
    explicit_features=true
    run_ratchet || failed+=(ratchet)
  fi
  if [ ${#failed[@]} -gt 0 ]; then
    note "FAILED: ${failed[*]}"
    return 1
  fi
  note "all passed: $*"
}

case "$cmd" in
  fmt|clippy|test|doc|msrv|deny|miri|fuzz|ratchet|conformance|ci) "run_$cmd" ;;
  fast) run_steps fmt clippy test doc ;;
  full) run_steps fmt clippy test doc msrv deny ;;
  *) usage ;;
esac
