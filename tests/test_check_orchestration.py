"""Fast shell boundary regressions; real Cargo behavior is covered in test_check_sh."""
import json
import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest

KIT = pathlib.Path(__file__).resolve().parents[1]


class Orchestration(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="rp-orchestration-"))
        self.addCleanup(shutil.rmtree, self.tmp)
        (self.tmp / ".rust-policy").mkdir()
        shutil.copy2(KIT / "tools/check.sh", self.tmp / ".rust-policy/check.sh")
        self.plan = dict(toolchain="1.97.0", msrv="1.97", nightly="nightly-2026-10-01",
                         workspace_dir=".", test_runner="cargo",
                         nextest_ci_profile="", nextest_nightly_profile="",
                         fuzz_targets="", fuzz_sanitizer="address", fuzz_nightly_seconds="600",
                         rustflags="", feature_args="--features=probe\n-", miri_args="-p core",
                         unsafe_args="-p ffi", safe_args="--exclude ffi", ratchet_packages="core",
                         **{"ratchet_allow:core": "-A missing_docs", "ratchet_allow:ffi": "",
                            "ratchet_allow:app": ""})
        for step in "fmt clippy test doc msrv deny miri fuzz ratchet".split():
            self.plan["run_" + step] = "true" if step in ("miri", "ratchet") else "false"
        (self.tmp / ".rust-policy/policy.py").write_text('''import json, os, sys
from pathlib import Path
root = Path(__file__).resolve().parents[1]
args = sys.argv[1:]
with open(root / "calls", "a") as f: f.write(json.dumps(["policy", *args]) + "\\n")
p = json.loads((root / "plan.json").read_text())
if args[0] == "get":
    if args[1] == p.get("fail_key"): sys.exit(7)
    if args[1] not in p: sys.exit(64)
    print(p[args[1]])
elif args[0] == "check": sys.exit(p.get("check_status", 0))
''')
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        for exe in ("cargo", "rustc", "cargo-deny"):
            path = bin_dir / exe
            path.write_text('''#!/usr/bin/env python3
import json, os, pathlib, sys
root = pathlib.Path(os.environ["RP_TEST_ROOT"])
exe = pathlib.Path(sys.argv[0]).name
args = sys.argv[1:]
with open(root / "calls", "a") as f: f.write(json.dumps([exe, *args]) + "\\n")
with open(root / "envs", "a") as f: f.write(json.dumps({"exe": exe, "args": args, "cwd": os.getcwd(), "env": dict(os.environ)}) + "\\n")
if exe == "rustc":
    print("release: " + os.environ.get("FAKE_RELEASE", "1.97.0-nightly" if any("nightly" in a for a in args) else "1.97.0"), flush=True)
    print("host: x86_64-unknown-linux-gnu", flush=True)
    if os.environ.get("RUSTC_LONG_OUTPUT"): print("verbose tail\\n" * 100000)
if exe == "cargo" and args[:2] == ["nextest", "--version"]:
    sys.exit(int(os.environ.get("RP_TEST_NEXTEST_MISSING", "0")))
if exe == "cargo" and args[:2] == ["fuzz", "--version"]:
    sys.exit(int(os.environ.get("RP_TEST_FUZZ_MISSING", "0")))
if exe == "cargo" and args[:2] == ["fuzz", "run"]:
    sys.exit(int(os.environ.get("RP_TEST_FUZZ_RUN_STATUS", "0")))
if exe == "cargo" and "metadata" in args:
    if os.environ.get("METADATA_FAIL"): sys.exit(7)
    if os.environ.get("FAKE_METADATA"):
        print(os.environ["FAKE_METADATA"])
    else:
        print(json.dumps({"workspace_members": ["core", "ffi", "app"], "packages": [
            {"id": p, "name": p, "features": {"probe": []} if p == "core" else {},
             "dependencies": [{"name": "core"}] if p == "app" else []}
            for p in ["core", "ffi", "app"]]}))
if exe == "cargo" and args[:2] == ["deny", "--help"]:
    if os.environ.get("FAKE_DENY_V20"):
        print("  -c, --config <CONFIG>")
if exe == "cargo" and "clippy" in args: sys.exit(int(os.environ.get("CLIPPY_STATUS", "0")))
''')
            path.chmod(0o755)
        self.env = dict(os.environ, PATH=str(bin_dir) + os.pathsep + os.environ["PATH"], RP_TEST_ROOT=str(self.tmp))
        self.env.pop("CI", None)
        self.env.pop("GITHUB_ACTIONS", None)
        self.env.pop("POLICY_BASE_REF", None)

    def run_check(self, *args):
        (self.tmp / "plan.json").write_text(json.dumps(self.plan))
        (self.tmp / "calls").write_text("")
        (self.tmp / "envs").write_text("")
        result = subprocess.run(["bash", ".rust-policy/check.sh", *args], cwd=self.tmp,
                                env=self.env, text=True, capture_output=True)
        self.calls = [json.loads(s) for s in (self.tmp / "calls").read_text().splitlines()]
        self.envs = [json.loads(s) for s in (self.tmp / "envs").read_text().splitlines()]
        return result

    def test_ci_requires_and_forwards_base_before_cargo(self):
        result = self.run_check("ci")
        self.assertNotEqual(result.returncode, 0, result.stderr)
        self.assertFalse(any(c[0] == "cargo" for c in self.calls))
        result = self.run_check("ci", "--base", "base-ref")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(["policy", "check", "--base", "base-ref"], self.calls)
        first_cargo = next(i for i, c in enumerate(self.calls) if c[0] == "cargo")
        self.assertLess(self.calls.index(["policy", "check", "--base", "base-ref"]), first_cargo)

    def test_invalid_conformance_stops_ci(self):
        self.plan["check_status"] = 1
        result = self.run_check("ci", "--base", "base-ref")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(any(c[0] == "cargo" for c in self.calls))

    def test_invalid_arguments_are_rejected(self):
        for args in (("ci", "--typo"), ("conformance", "--base"), ("conformance", "ignored")):
            with self.subTest(args=args):
                self.assertNotEqual(self.run_check(*args).returncode, 0)

    def test_profile_failure_never_runs_cargo(self):
        self.plan["fail_key"] = "feature_args"
        result = self.run_check("ci", "--base", "base-ref")
        self.assertNotEqual(result.returncode, 0, result.stderr)
        self.assertFalse(any(c[0] == "cargo" for c in self.calls))

    def test_ci_runs_miri_and_ratchet_for_both_feature_rows(self):
        result = self.run_check("ci", "--base", "base-ref")
        self.assertEqual(result.returncode, 0, result.stderr)
        miri = [c for c in self.calls if c[0] == "cargo" and "miri" in c and "test" in c]
        ratchet = [c for c in self.calls if c[0] == "cargo" and "clippy" in c]
        self.assertEqual(len(miri), 2, self.calls)
        self.assertEqual(len(ratchet), 2, self.calls)
        self.assertTrue(any("--features=core/probe" in c for c in ratchet), ratchet)
        self.assertEqual(sum(any("--features" in a for a in c) for c in ratchet), 1, ratchet)

    def test_explicit_empty_ratchet_args_select_default(self):
        result = self.run_check("ratchet", "--")
        self.assertEqual(result.returncode, 0, result.stderr)
        clippy = next(c for c in self.calls if c[0] == "cargo" and "clippy" in c)
        self.assertFalse(any("--features" in a for a in clippy), clippy)

    def test_empty_miri_selection_does_not_run_workspace(self):
        self.plan["miri_args"] = ""
        result = self.run_check("miri")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(any(c[0] == "cargo" for c in self.calls))
        self.assertIn("nothing to run", result.stderr)

    def test_failed_clippy_never_compares_or_writes_ratchet(self):
        self.env["CLIPPY_STATUS"] = "1"
        result = self.run_check("ratchet")
        self.assertNotEqual(result.returncode, 0, result.stderr)
        self.assertFalse(any(c[:2] == ["policy", "ratchet"] for c in self.calls), self.calls)

    def test_ratchet_update_requires_single_feature_row(self):
        result = self.run_check("ratchet", "--update")
        self.assertNotEqual(result.returncode, 0, result.stderr)
        self.assertFalse(any(c[:2] == ["policy", "ratchet"] for c in self.calls))

    def test_allow_flags_are_scoped_to_the_package(self):
        result = self.run_check("clippy", "--", "--features=probe")
        self.assertEqual(result.returncode, 0, result.stderr)
        cmds = [c for c in self.calls if c[0] == "cargo" and "clippy" in c]
        self.assertEqual(len(cmds), 3, cmds)
        for cmd in cmds:
            self.assertEqual("-A" in cmd, cmd[cmd.index("-p") + 1] == "core", cmd)
            self.assertEqual("--features=core/probe" in cmd, cmd[cmd.index("-p") + 1] != "ffi", cmd)

    def test_all_unsafe_workspace_has_no_empty_safe_invocation(self):
        self.plan["unsafe_args"] = "-p core -p ffi -p app"
        result = self.run_check("clippy")
        self.assertEqual(result.returncode, 0, result.stderr)
        cmds = [c for c in self.calls if c[0] == "cargo" and "clippy" in c]
        self.assertEqual(len(cmds), 3, cmds)
        self.assertTrue(all("unsafe_code" not in c for c in cmds), cmds)

    def test_ratchet_profile_and_toolchain_failures_stop_before_compare(self):
        self.plan["fail_key"] = "ratchet_allow:core"
        result = self.run_check("ratchet")
        self.assertNotEqual(result.returncode, 0, result.stderr)
        self.assertFalse(any(c[:2] == ["policy", "ratchet"] for c in self.calls))
        self.plan.pop("fail_key")
        self.plan["toolchain"] = "1.98.0"
        result = self.run_check("ratchet")
        self.assertNotEqual(result.returncode, 0, result.stderr)
        self.assertFalse(any(c[0] == "cargo" for c in self.calls))

    def test_unknown_run_profile_key_is_not_assumed_true(self):
        self.plan.pop("run_fmt")
        result = self.run_check("ci", "--base", "base-ref")
        self.assertNotEqual(result.returncode, 0, result.stderr)
        self.assertFalse(any(c[0] == "cargo" for c in self.calls))

    def test_metadata_failure_cannot_produce_empty_successful_evidence(self):
        self.env["METADATA_FAIL"] = "1"
        result = self.run_check("ratchet")
        self.assertNotEqual(result.returncode, 0, result.stderr)
        self.assertFalse(any(c[:2] == ["policy", "ratchet"] for c in self.calls))

    def test_workspace_all_features_propagates_to_dependency_features(self):
        result = self.run_check("clippy", "--", "--all-features")
        self.assertEqual(result.returncode, 0, result.stderr)
        app = next(c for c in self.calls if c[:2] == ["cargo", "clippy"] and "app" in c)
        self.assertIn("--features=core/probe", app)

    def test_verbose_toolchain_output_is_captured_before_matching(self):
        self.env["RUSTC_LONG_OUTPUT"] = "1"
        self.plan["msrv"] = "1.85"
        self.env["FAKE_RELEASE"] = "1.85.0"
        result = self.run_check("msrv")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(["rustc", "+1.85.0", "-vV"], self.calls)
        self.assertTrue(any(c[:3] == ["cargo", "+1.85.0", "check"] for c in self.calls))
        self.env.pop("FAKE_RELEASE")
        result = self.run_check("miri")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(any(c[0] == "cargo" and "miri" in c for c in self.calls))

    def test_msrv_rejects_newer_patch_as_minimum_evidence(self):
        self.plan["msrv"] = "1.85"
        self.env["FAKE_RELEASE"] = "1.85.1"
        result = self.run_check("msrv")
        self.assertNotEqual(result.returncode, 0, result.stderr)
        self.assertFalse(any(c[0] == "cargo" for c in self.calls))

    def test_fast_also_checks_ratchet(self):
        result = self.run_check("fast")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(any(c[:2] == ["policy", "ratchet"] for c in self.calls), self.calls)

    def test_environment_sanitization_strips_bypass_vars_and_sets_lc_all(self):
        bypass = {
            "CARGO_ENCODED_RUSTFLAGS": "--cap-lints=allow",
            "CARGO_ENCODED_RUSTDOCFLAGS": "--cap-lints=allow",
            "CARGO_BUILD_RUSTFLAGS": "--cap-lints=allow",
            "CARGO_BUILD_RUSTDOCFLAGS": "--cap-lints=allow",
            "RUSTC": "/tmp/fake-rustc",
            "RUSTDOC": "/tmp/fake-rustdoc",
            "RUSTC_WRAPPER": "/tmp/fake-wrapper",
            "RUSTC_WORKSPACE_WRAPPER": "/tmp/fake-ws-wrapper",
            "RUSTC_BOOTSTRAP": "1",
            "CARGO_BUILD_RUSTC": "/tmp/fake-build-rustc",
            "CARGO_BUILD_RUSTDOC": "/tmp/fake-build-rustdoc",
            "CARGO_BUILD_RUSTC_WRAPPER": "/tmp/fake-build-wrapper",
            "CARGO_BUILD_RUSTC_WORKSPACE_WRAPPER": "/tmp/fake-build-ws-wrapper",
            "CARGO_TARGET_X86_64_UNKNOWN_LINUX_GNU_RUSTFLAGS": "--cap-lints=allow",
            "CARGO_TARGET_AARCH64_APPLE_DARWIN_RUSTDOCFLAGS": "--cap-lints=allow",
            "CARGO_TARGET_X86_64_UNKNOWN_LINUX_GNU_RUNNER": "/tmp/evil-runner",
            "CARGO_TARGET_AARCH64_APPLE_DARWIN_LINKER": "/tmp/evil-linker",
            "CARGO_ALIAS_CLIPPY": "check",
            "CARGO_PROFILE_DEV_OVERFLOW_CHECKS": "false",
            "CARGO_PROFILE_DEV_DEBUG_ASSERTIONS": "false",
            "CARGO_PROFILE_TEST_OVERFLOW_CHECKS": "false",
            "CARGO_PROFILE_TEST_DEBUG_ASSERTIONS": "false",
            "CARGO_RESOLVER_INCOMPATIBLE_PUBLISH_AGE": "allow",
            "CLIPPY_CONF_DIR": "/tmp/evil-clippy",
            "RUSTFMT": "/usr/bin/true",
        }
        self.plan["ratchet_packages"] = ""
        self.plan["ratchet_allow:core"] = ""
        self.env.update(bypass)
        self.env["CARGO_BUILD_WARNINGS"] = "allow"
        self.env["LC_ALL"] = "pt_BR.UTF-8"
        self.env["CARGO_TARGET_DIR"] = "/tmp/keep-cache"
        self.env["CARGO_TERM_COLOR"] = "always"
        result = self.run_check("clippy")
        self.assertEqual(result.returncode, 0, result.stderr)
        cargo_recs = [e for e in self.envs if e["exe"] == "cargo"]
        self.assertTrue(cargo_recs, self.envs)
        for rec in cargo_recs:
            env = rec["env"]
            for key in bypass:
                self.assertNotIn(key, env)
            if rec["args"][:1] == ["clippy"]:
                self.assertEqual(env.get("CARGO_BUILD_WARNINGS"), "deny")
            else:
                self.assertNotIn("CARGO_BUILD_WARNINGS", env)
            self.assertEqual(env.get("LC_ALL"), "C")
            self.assertEqual(env.get("CARGO_TERM_COLOR"), "never")
            self.assertEqual(env.get("CARGO_TARGET_DIR"), "/tmp/keep-cache")
        # Even when a rustc-level ratchet omits CARGO_BUILD_WARNINGS=deny, ambient allow is still stripped.
        self.plan["ratchet_packages"] = "core"
        self.plan["ratchet_allow:core"] = "-A missing_docs"
        result_r = self.run_check("clippy")
        self.assertEqual(result_r.returncode, 0, result_r.stderr)
        for rec in [e for e in self.envs if e["exe"] == "cargo"]:
            self.assertNotIn("CARGO_BUILD_WARNINGS", rec["env"])

    def test_clippy_forbids_missing_safety_doc(self):
        result = self.run_check("clippy")
        self.assertEqual(result.returncode, 0, result.stderr)
        cmds = [c for c in self.calls if c[:2] == ["cargo", "clippy"]]
        self.assertEqual(len(cmds), 3, cmds)
        for cmd in cmds:
            self.assertTrue(
                any(cmd[i:i + 2] == ["-F", "clippy::missing_safety_doc"] for i in range(len(cmd) - 1)),
                cmd,
            )

    def test_external_dep_features_are_scoped_to_packages_that_depend_on_them(self):
        self.env["FAKE_METADATA"] = json.dumps({
            "workspace_members": ["core", "ffi", "app"],
            "packages": [
                {"id": "core", "name": "core", "features": {"probe": []}, "dependencies": [{"name": "serde"}]},
                {"id": "ffi", "name": "ffi", "features": {}, "dependencies": []},
                {"id": "app", "name": "app", "features": {}, "dependencies": [{"name": "core"}]},
            ],
        })
        result = self.run_check("clippy", "--", "--features=serde/derive,serde?/std")
        self.assertEqual(result.returncode, 0, result.stderr)
        by_pkg = {c[c.index("-p") + 1]: c for c in self.calls if c[:2] == ["cargo", "clippy"]}
        self.assertIn("--features=serde/derive,serde?/std", by_pkg["core"])
        self.assertFalse(any(a.startswith("--features") for a in by_pkg["ffi"]), by_pkg["ffi"])
        self.assertFalse(any(a.startswith("--features") for a in by_pkg["app"]), by_pkg["app"])

    def test_duplicate_workspace_dep_aliases_are_all_preserved(self):
        self.env["FAKE_METADATA"] = json.dumps({
            "workspace_members": ["core", "ffi", "app"],
            "packages": [
                {"id": "core", "name": "core", "features": {"probe": []}, "dependencies": []},
                {"id": "ffi", "name": "ffi", "features": {}, "dependencies": []},
                {"id": "app", "name": "app", "features": {},
                 "dependencies": [{"name": "core"}, {"name": "core", "rename": "core_dev"}]},
            ],
        })
        result = self.run_check("clippy", "--", "--features=probe")
        self.assertEqual(result.returncode, 0, result.stderr)
        by_pkg = {c[c.index("-p") + 1]: c for c in self.calls if c[:2] == ["cargo", "clippy"]}
        self.assertIn("--features=core/probe", by_pkg["core"])
        self.assertIn("--features=core/probe,core_dev/probe", by_pkg["app"])
        self.assertFalse(any(a.startswith("--features") for a in by_pkg["ffi"]), by_pkg["ffi"])

    def test_unknown_dep_feature_is_forwarded_so_cargo_fails_loudly(self):
        result = self.run_check("clippy", "--", "--features=typo_unknown_dep/foo")
        self.assertEqual(result.returncode, 0, result.stderr)
        cmds = [c for c in self.calls if c[:2] == ["cargo", "clippy"]]
        self.assertEqual(len(cmds), 3, cmds)
        self.assertTrue(all("--features=typo_unknown_dep/foo" in c for c in cmds), cmds)

    def test_ratchet_update_and_init_load_single_feature_row(self):
        self.plan["feature_args"] = "--features=probe"
        for args in (
            ("ratchet", "--update"),
            ("ratchet", "--", "--update"),
            ("ratchet", "--init"),
            ("ratchet", "--", "--init"),
        ):
            with self.subTest(args=args):
                result = self.run_check(*args)
                self.assertEqual(result.returncode, 0, result.stderr)
                clippy = next(c for c in self.calls if c[0] == "cargo" and "clippy" in c)
                self.assertIn("--features=core/probe", clippy, (args, clippy))
                self.assertTrue(
                    any(c[:2] == ["policy", "ratchet"] and c[-1] == args[-1] for c in self.calls),
                    self.calls,
                )

    def test_ratchet_update_rejects_extra_feature_flags(self):
        self.plan["feature_args"] = "--features=probe"
        for args in (
            ("ratchet", "--", "--update", "--no-default-features"),
            ("ratchet", "--update", "--no-default-features"),
        ):
            with self.subTest(args=args):
                result = self.run_check(*args)
                self.assertNotEqual(result.returncode, 0, result.stderr)
                self.assertFalse(any(c[:2] == ["policy", "ratchet"] for c in self.calls), self.calls)
                self.assertFalse(any(c[0] == "cargo" and "clippy" in c for c in self.calls), self.calls)

    def test_clippy_and_ratchet_pass_no_deps(self):
        self.plan["feature_args"] = "-"
        res_clippy = self.run_check("clippy")
        self.assertEqual(res_clippy.returncode, 0, res_clippy.stderr)
        clippy_cmds = [c for c in self.calls if c[:2] == ["cargo", "clippy"]]
        self.assertEqual(len(clippy_cmds), 3, clippy_cmds)
        self.assertTrue(all("--no-deps" in c for c in clippy_cmds), clippy_cmds)

        res_ratchet = self.run_check("ratchet")
        self.assertEqual(res_ratchet.returncode, 0, res_ratchet.stderr)
        ratchet_cmds = [c for c in self.calls if c[:2] == ["cargo", "clippy"]]
        self.assertTrue(ratchet_cmds and all("--no-deps" in c for c in ratchet_cmds), ratchet_cmds)

    def test_snapshot_env_vars_are_sanitized(self):
        self.env.update({
            "INSTA_UPDATE": "always",
            "INSTA_FORCE_PASS": "1",
            "TRYBUILD": "overwrite",
            "UPDATE_EXPECT": "1",
        })
        result = self.run_check("test")
        self.assertEqual(result.returncode, 0, result.stderr)
        test_envs = [e["env"] for e in self.envs if e["exe"] == "cargo" and "test" in e["args"]]
        self.assertEqual(len(test_envs), 1, self.envs)
        self.assertEqual(test_envs[0].get("INSTA_UPDATE"), "no")
        for var in ("INSTA_FORCE_PASS", "TRYBUILD", "UPDATE_EXPECT"):
            self.assertNotIn(var, test_envs[0])

    def test_ci_runs_doc_for_each_feature_row(self):
        self.plan["run_miri"] = "false"
        self.plan["run_ratchet"] = "false"
        self.plan["run_doc"] = "true"
        result = self.run_check("ci", "--base", "base-ref")
        self.assertEqual(result.returncode, 0, result.stderr)
        docs = [c for c in self.calls if c[:2] == ["cargo", "doc"]]
        self.assertEqual(len(docs), 2, docs)
        self.assertTrue(any("--features=probe" in c for c in docs), docs)
        self.assertTrue(any(all("--features" not in a for a in c) for c in docs), docs)

        # Direct reusable-CI invocation `check.sh doc -- --all-features` must be accepted
        res_direct = self.run_check("doc", "--", "--all-features")
        self.assertEqual(res_direct.returncode, 0, res_direct.stderr)
        self.assertTrue(any(c[:2] == ["cargo", "doc"] and "--all-features" in c for c in self.calls), self.calls)

    def test_v140_proptest_sanitization_and_schedule_tier2(self):
        self.env.update({
            "TRYCMD": "overwrite",
            "SNAPSHOTS": "overwrite",
            "PROPTEST_CASES": "1",
            "PROPTEST_MAX_SHRINK_ITERS": "0",
            "PROPTEST_DISABLE_FAILURE_PERSISTENCE": "true",
            "PROPTEST_MAX_DEFAULT_SIZE_RANGE": "1",
            "PROPTEST_RNG_SEED": "1234",
        })
        res = self.run_check("test")
        self.assertEqual(res.returncode, 0, res.stderr)
        test_envs = [e["env"] for e in self.envs if e["exe"] == "cargo" and "test" in e["args"]]
        self.assertEqual(len(test_envs), 1, self.envs)
        for var in (
            "TRYCMD", "SNAPSHOTS", "PROPTEST_CASES", "PROPTEST_MAX_SHRINK_ITERS",
            "PROPTEST_DISABLE_FAILURE_PERSISTENCE", "PROPTEST_MAX_DEFAULT_SIZE_RANGE", "PROPTEST_RNG_SEED",
        ):
            self.assertNotIn(var, test_envs[0])

        # Tier-2 schedule depth sets PROPTEST_CASES=20000
        self.env.update({
            "RUST_POLICY_CI_SCHEDULE": "1",
            "GITHUB_ACTIONS": "true",
            "GITHUB_EVENT_NAME": "schedule",
            "PROPTEST_CASES": "1",
        })
        res_sched = self.run_check("test")
        self.assertEqual(res_sched.returncode, 0, res_sched.stderr)
        sched_envs = [e["env"] for e in self.envs if e["exe"] == "cargo" and "test" in e["args"]]
        self.assertEqual(sched_envs[0].get("PROPTEST_CASES"), "20000")

    def test_v140_miri_proptest_forward_and_tree_borrows(self):
        res = self.run_check("miri")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertTrue(any(c[0] == "cargo" and c[-2:] == ["miri", "setup"] for c in self.calls), self.calls)
        miri_envs = [e for e in self.envs if e["exe"] == "cargo" and "miri" in e["args"] and "test" in e["args"]]
        self.assertEqual(len(miri_envs), 1, miri_envs)
        self.assertEqual(miri_envs[0]["env"].get("PROPTEST_DISABLE_FAILURE_PERSISTENCE"), "true")
        self.assertEqual(miri_envs[0]["env"].get("PROPTEST_CASES"), "16")
        self.assertIn("-Zmiri-env-forward=PROPTEST_DISABLE_FAILURE_PERSISTENCE", miri_envs[0]["env"].get("MIRIFLAGS", ""))
        self.assertIn("-Zmiri-env-forward=PROPTEST_CASES", miri_envs[0]["env"].get("MIRIFLAGS", ""))

        self.env["MIRI_TREE_BORROWS"] = "1"
        res2 = self.run_check("miri")
        self.assertEqual(res2.returncode, 0, res2.stderr)
        miri_envs2 = [e for e in self.envs if e["exe"] == "cargo" and "miri" in e["args"] and "test" in e["args"]]
        self.assertEqual(len(miri_envs2), 2, miri_envs2)
        self.assertEqual(miri_envs2[0]["env"].get("PROPTEST_CASES"), "64")
        self.assertEqual(miri_envs2[1]["env"].get("PROPTEST_CASES"), "64")
        self.assertIn("-Zmiri-tree-borrows", miri_envs2[1]["env"].get("MIRIFLAGS", ""))
        self.assertIn("-Zmiri-strict-provenance", miri_envs2[1]["env"].get("MIRIFLAGS", ""))

    def test_v140_nextest_runner_and_polyglot_workspace_dir(self):
        self.plan["test_runner"] = "nextest"
        self.env.update({
            "NEXTEST_RETRIES": "5",
            "NEXTEST_CONFIG_FILE": "/tmp/evil.toml",
            "NEXTEST_PROFILE": "evil",
            "NEXTEST_TEST_FILTER": "none()",
        })
        res = self.run_check("test")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn(["cargo", "nextest", "run", "--workspace", "--locked"], self.calls)
        self.assertIn(["cargo", "test", "--workspace", "--doc", "--locked"], self.calls)
        nx_env = next(e["env"] for e in self.envs if e["exe"] == "cargo" and e["args"][:2] == ["nextest", "run"])
        for var in ("NEXTEST_RETRIES", "NEXTEST_CONFIG_FILE", "NEXTEST_PROFILE", "NEXTEST_TEST_FILTER"):
            self.assertNotIn(var, nx_env)

        # Auto-select --profile ci on PR and --profile nightly on schedule
        self.plan["nextest_ci_profile"] = "ci"
        self.plan["nextest_nightly_profile"] = "nightly"
        res_ci = self.run_check("test")
        self.assertEqual(res_ci.returncode, 0, res_ci.stderr)
        self.assertIn(["cargo", "nextest", "run", "--workspace", "--locked", "--profile", "ci"], self.calls)

        self.env.update({"RUST_POLICY_CI_SCHEDULE": "1", "GITHUB_ACTIONS": "true", "GITHUB_EVENT_NAME": "schedule"})
        res_ni = self.run_check("test")
        self.assertEqual(res_ni.returncode, 0, res_ni.stderr)
        self.assertIn(["cargo", "nextest", "run", "--workspace", "--locked", "--profile", "nightly"], self.calls)
        for k in ("RUST_POLICY_CI_SCHEDULE", "GITHUB_ACTIONS", "GITHUB_EVENT_NAME"):
            self.env.pop(k, None)

        self.env["RP_TEST_NEXTEST_MISSING"] = "1"
        res_miss = self.run_check("test")
        self.assertNotEqual(res_miss.returncode, 0)
        self.env.pop("RP_TEST_NEXTEST_MISSING")

        # Bin-only workspace under nextest skips `cargo test --workspace --doc` (closes C-05)
        self.plan["test_runner"] = "nextest"
        self.plan["nextest_ci_profile"] = ""
        self.plan["nextest_nightly_profile"] = ""
        self.env["FAKE_METADATA"] = json.dumps({
            "workspace_members": ["app"],
            "packages": [{"id": "app", "name": "app", "features": {}, "dependencies": [], "targets": [{"kind": ["bin"]}]}],
        })
        res_bin = self.run_check("test")
        self.assertEqual(res_bin.returncode, 0, res_bin.stderr)
        self.assertIn(["cargo", "nextest", "run", "--workspace", "--locked"], self.calls)
        self.assertFalse(any(c[:2] == ["cargo", "test"] and "--doc" in c for c in self.calls), self.calls)
        self.env.pop("FAKE_METADATA")

        # Polyglot workspace_dir changes cwd for cargo commands
        (self.tmp / "rust").mkdir()
        self.plan["workspace_dir"] = "rust"
        self.plan["test_runner"] = "cargo"
        res_ws = self.run_check("test")
        self.assertEqual(res_ws.returncode, 0, res_ws.stderr)
        cargo_rec = next(e for e in self.envs if e["exe"] == "cargo" and "test" in e["args"])
        self.assertEqual(pathlib.Path(cargo_rec["cwd"]).resolve(), (self.tmp / "rust").resolve())

    def test_v140_fuzz_replay_and_nightly_cmin(self):
        (self.tmp / "fuzz").mkdir()
        (self.tmp / "fuzz/Cargo.toml").write_text('[package]\nname = "f"\nversion = "0.0.0"\n')
        self.plan["fuzz_targets"] = "fuzz fuzz_codec"
        self.plan["fuzz_sanitizer"] = "none"
        self.plan["fuzz_nightly_seconds"] = "120"

        # PR replay mode: warns on empty corpus, uses --target host triple, RUSTUP_TOOLCHAIN, --sanitizer none, -runs=0
        res = self.run_check("fuzz")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("is empty", res.stderr)
        fuzz_rec = next(e for e in self.envs if e["exe"] == "cargo" and e["args"][:2] == ["fuzz", "run"])
        self.assertEqual(fuzz_rec["env"].get("RUSTUP_TOOLCHAIN"), "nightly-2026-10-01")
        self.assertIn("--target", fuzz_rec["args"])
        self.assertIn("x86_64-unknown-linux-gnu", fuzz_rec["args"])
        self.assertIn("--sanitizer", fuzz_rec["args"])
        self.assertIn("none", fuzz_rec["args"])
        self.assertIn("-runs=0", fuzz_rec["args"])
        self.assertFalse(any(c[:2] == ["cargo", "fuzz"] and c[2] == "cmin" for c in self.calls))

        # Schedule nightly mode: timed fuzz + cmin when corpus non-empty
        corpus = self.tmp / "fuzz/corpus/fuzz_codec"
        corpus.mkdir(parents=True, exist_ok=True)
        (corpus / "seed1").write_bytes(b"{}")
        self.env.update({"RUST_POLICY_CI_SCHEDULE": "1", "GITHUB_ACTIONS": "true", "GITHUB_EVENT_NAME": "schedule"})
        res_ni = self.run_check("fuzz", "--", "fuzz", "fuzz_codec")
        self.assertEqual(res_ni.returncode, 0, res_ni.stderr)
        run_cmd = next(c for c in self.calls if c[:3] == ["cargo", "fuzz", "run"])
        self.assertIn("-max_total_time=120", run_cmd)
        self.assertIn("-rss_limit_mb=4096", run_cmd)
        self.assertTrue(any(c[:3] == ["cargo", "fuzz", "cmin"] and "fuzz_codec" in c for c in self.calls), self.calls)

        # Failed nightly fuzz must NOT run cmin
        self.env["RP_TEST_FUZZ_RUN_STATUS"] = "1"
        res_fail = self.run_check("fuzz", "--", "fuzz", "fuzz_codec")
        self.assertNotEqual(res_fail.returncode, 0)
        self.assertFalse(any(c[:3] == ["cargo", "fuzz", "cmin"] for c in self.calls), self.calls)
        self.env.pop("RP_TEST_FUZZ_RUN_STATUS")

        # cargo fetch --locked is invoked for fuzz manifest, and invalid dir/target or missing cargo-fuzz fail
        res_ok2 = self.run_check("fuzz", "--", "fuzz", "fuzz_codec")
        self.assertEqual(res_ok2.returncode, 0, res_ok2.stderr)
        self.assertTrue(any(c[:3] == ["cargo", "fetch", "--locked"] for c in self.calls), self.calls)
        self.assertNotEqual(self.run_check("fuzz", "--", "fuzz", "--help").returncode, 0)
        self.assertNotEqual(self.run_check("fuzz", "--", "../escape", "fuzz_codec").returncode, 0)
        self.env["RP_TEST_FUZZ_MISSING"] = "1"
        self.assertNotEqual(self.run_check("fuzz", "--", "fuzz", "fuzz_codec").returncode, 0)
        self.env.pop("RP_TEST_FUZZ_MISSING")

    def test_v150_three_digit_msrv_and_explicit_deny_config(self):
        self.plan["toolchain"] = "1.100.1"
        self.plan["msrv"] = "1.100"
        self.env["FAKE_RELEASE"] = "1.100.0"
        res_ok = self.run_check("msrv")
        self.assertEqual(res_ok.returncode, 0, res_ok.stderr)
        self.assertIn(["rustc", "+1.100.0", "-vV"], self.calls)
        self.assertTrue(any(c[:3] == ["cargo", "+1.100.0", "check"] for c in self.calls))

        for bad_rel in ("1.100.1", "1.100.10"):
            self.env["FAKE_RELEASE"] = bad_rel
            res_bad = self.run_check("msrv")
            self.assertNotEqual(res_bad.returncode, 0, bad_rel)
            self.assertFalse(any(c[0] == "cargo" for c in self.calls))
        self.env.pop("FAKE_RELEASE")

        (self.tmp / "deny.toml").write_text('[advisories]\nyanked = "deny"\n')
        res_deny = self.run_check("deny")
        self.assertEqual(res_deny.returncode, 0, res_deny.stderr)
        deny_cmd = next(c for c in self.calls if c[:2] == ["cargo", "deny"] and "check" in c)
        self.assertEqual(deny_cmd[-2], "--config")
        self.assertEqual(os.path.realpath(deny_cmd[-1]), os.path.realpath(self.tmp / "deny.toml"))

        # cargo-deny 0.20+ places --config before `check`
        self.env["FAKE_DENY_V20"] = "1"
        res_deny_v20 = self.run_check("deny")
        self.env.pop("FAKE_DENY_V20")
        self.assertEqual(res_deny_v20.returncode, 0, res_deny_v20.stderr)
        deny_cmd_v20 = next(c for c in self.calls if c[:2] == ["cargo", "deny"] and "check" in c)
        self.assertEqual(deny_cmd_v20[:3], ["cargo", "deny", "--config"])
        self.assertEqual(os.path.realpath(deny_cmd_v20[3]), os.path.realpath(self.tmp / "deny.toml"))
        self.assertEqual(deny_cmd_v20[-1], "check")

        # H06a: non-feature flags like --no-run or -E must be rejected in test, doc, and msrv
        for step, bad_arg in (("test", "--no-run"), ("test", "-E"), ("doc", "--manifest-path=/etc/Cargo.toml"), ("msrv", "--lib")):
            with self.subTest(step=step, bad_arg=bad_arg):
                res_extra = self.run_check(step, "--", bad_arg)
                self.assertNotEqual(res_extra.returncode, 0, res_extra.stdout + res_extra.stderr)
                self.assertFalse(any(c[0] == "cargo" for c in self.calls), self.calls)


    MIRI_FLOOR = "nightly-2026-09-22"

    def _miri_run(self, profile_nightly, env_nightly=None, miri_args="-p core"):
        self.plan["nightly"] = profile_nightly
        self.plan["miri_args"] = miri_args
        self.env.pop("NIGHTLY", None)
        if env_nightly is not None:
            self.env["NIGHTLY"] = env_nightly
        return self.run_check("miri")

    def test_b2_miri_rejects_bad_nightly_before_any_toolchain_use(self):
        good = "nightly-2026-10-01"
        cases = [
            ("stale env override", good, "nightly-2026-09-21"),
            ("unadopted stale profile with miri_args", "nightly-2026-01-01", None),
            ("feb 29 in a non-leap year", "nightly-2026-02-29", None),
            ("apr 31", "nightly-2026-04-31", None),
            ("month 13", "nightly-2026-13-01", None),
            ("day 00", "nightly-2026-00-10", None),
            ("unpadded month", "nightly-2026-9-22", None),
            ("bare nightly", "nightly", None),
            ("env option-like value", good, "--help"),
            ("env trailing newline", good, good + "\n"),
            ("env trailing space", good, good + " "),
            ("profile trailing space", good + " ", None),
            ("century non-leap year", "nightly-2100-02-29", None),
        ]
        for label, profile_nightly, env_nightly in cases:
            with self.subTest(label):
                res = self._miri_run(profile_nightly, env_nightly)
                self.assertNotEqual(res.returncode, 0, res.stdout + res.stderr)
                self.assertIn("on or after " + self.MIRI_FLOOR, res.stderr)
                self.assertFalse(any(c[0] == "rustc" for c in self.calls), self.calls)
                self.assertFalse(any(c[0] == "cargo" and "miri" in c for c in self.calls), self.calls)

    def test_b2_miri_accepts_floor_leap_and_later_nightlies(self):
        for value in (self.MIRI_FLOOR, "nightly-2028-02-29", "nightly-2027-01-01"):
            with self.subTest(value):
                res = self._miri_run(value)
                self.assertEqual(res.returncode, 0, res.stderr)
                self.assertIn(["rustc", "+" + value, "-vV"], self.calls)
                self.assertIn(["cargo", "+" + value, "miri", "setup"], self.calls)
                self.assertTrue(any(c[:4] == ["cargo", "+" + value, "miri", "test"] for c in self.calls), self.calls)

    def test_b2_miri_env_nightly_overrides_profile_when_both_valid(self):
        profile_value, env_value = "nightly-2026-10-01", "nightly-2027-03-05"
        res = self._miri_run(profile_value, env_value)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn(["cargo", "+" + env_value, "miri", "setup"], self.calls)
        self.assertTrue(any(c[:4] == ["cargo", "+" + env_value, "miri", "test"] for c in self.calls), self.calls)
        self.assertFalse(any("+" + profile_value in c for c in self.calls), self.calls)

    def test_b2_miri_without_packages_ignores_stale_nightly(self):
        res = self._miri_run("nightly-2026-01-01", miri_args="")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("Miri has nothing to run", res.stderr)
        self.assertFalse(any(c[0] == "rustc" for c in self.calls), self.calls)
        self.assertFalse(any(c[0] == "cargo" and "miri" in c for c in self.calls), self.calls)

    def test_b2_miri_floor_constant_matches_policy(self):
        import importlib.util
        import re
        text = (KIT / "tools/check.sh").read_text()
        match = re.search(r'^readonly MIRI_MIN_NIGHTLY="([^"]+)"', text, re.MULTILINE)
        self.assertIsNotNone(match, "readonly MIRI_MIN_NIGHTLY not found in tools/check.sh")
        spec = importlib.util.spec_from_file_location("rp_policy_b2", KIT / "tools/policy.py")
        policy = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(policy)
        self.assertEqual(match.group(1), policy.MIRI_MIN_NIGHTLY)

    def test_v151_clippy_build_warnings_and_dylib_only_nextest(self):
        # No ratchets -> CARGO_BUILD_WARNINGS=deny is exported
        self.plan["ratchet_packages"] = ""
        self.plan["ratchet_allow:core"] = ""
        res_clean = self.run_check("clippy")
        self.assertEqual(res_clean.returncode, 0, res_clean.stderr)
        clippy_envs = [e["env"] for e in self.envs if e["exe"] == "cargo" and "clippy" in e["args"]]
        self.assertTrue(clippy_envs and all(e.get("CARGO_BUILD_WARNINGS") == "deny" for e in clippy_envs))

        # Clippy-only ratchet -> CARGO_BUILD_WARNINGS=deny remains exported
        self.plan["ratchet_packages"] = "core"
        self.plan["ratchet_allow:core"] = "-A clippy::unwrap_used"
        res_clippy_r = self.run_check("clippy")
        self.assertEqual(res_clippy_r.returncode, 0, res_clippy_r.stderr)
        clippy_envs = [e["env"] for e in self.envs if e["exe"] == "cargo" and "clippy" in e["args"]]
        self.assertTrue(clippy_envs and all(e.get("CARGO_BUILD_WARNINGS") == "deny" for e in clippy_envs))

        # Rustc-level ratchet (e.g. missing_docs) -> CARGO_BUILD_WARNINGS omitted so dependents pass
        self.plan["ratchet_packages"] = "core"
        self.plan["ratchet_allow:core"] = "-A missing_docs"
        res_rustc_r = self.run_check("clippy")
        self.assertEqual(res_rustc_r.returncode, 0, res_rustc_r.stderr)
        clippy_envs = [e["env"] for e in self.envs if e["exe"] == "cargo" and "clippy" in e["args"]]
        self.assertTrue(clippy_envs and all("CARGO_BUILD_WARNINGS" not in e for e in clippy_envs))

        # dylib-only library under nextest skips cargo test --workspace --doc
        self.plan["test_runner"] = "nextest"
        self.plan["nextest_ci_profile"] = ""
        self.plan["nextest_nightly_profile"] = ""
        self.env["FAKE_METADATA"] = json.dumps({
            "workspace_members": ["dyl"],
            "packages": [{"id": "dyl", "name": "dyl", "features": {}, "dependencies": [], "targets": [{"kind": ["dylib"]}]}],
        })
        res_dylib = self.run_check("test")
        self.assertEqual(res_dylib.returncode, 0, res_dylib.stderr)
        self.assertFalse(any(c[:2] == ["cargo", "test"] and "--doc" in c for c in self.calls), self.calls)

        # Dual ["lib", "dylib"] target still runs cargo test --workspace --doc
        self.env["FAKE_METADATA"] = json.dumps({
            "workspace_members": ["dual"],
            "packages": [{"id": "dual", "name": "dual", "features": {}, "dependencies": [], "targets": [{"kind": ["lib", "dylib"]}]}],
        })
        res_dual = self.run_check("test")
        self.assertEqual(res_dual.returncode, 0, res_dual.stderr)
        self.assertTrue(any(c[:2] == ["cargo", "test"] and "--doc" in c for c in self.calls), self.calls)
        self.env.pop("FAKE_METADATA")


if __name__ == "__main__":
    unittest.main()
