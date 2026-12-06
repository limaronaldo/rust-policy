"""Conformance (P00 to P19), plan and verify, against consumers built by install.py."""
import datetime
import importlib.util
import json
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest

sys.path.insert(0, str(__import__("pathlib").Path(__file__).parent))
from helpers import KIT, commit, consumer, edit, minimal_consumer, policy, sh, template  # noqa: E402

TODAY = datetime.date.today()
V = (KIT / "VERSION").read_text().strip()
_spec = importlib.util.spec_from_file_location("policy", KIT / "tools/policy.py")
POLICY = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(POLICY)


def exc(i, kind, rule, scope, lint=None, created=None, expires=None):
    created = created or TODAY
    expires = expires or created + datetime.timedelta(days=60)
    lines = ["[[exception]]", f'id = "{i}"', f'kind = "{kind}"', f'rule = "{rule}"', f'scope = "{scope}"',
             'reason = "test"', 'approved_in = "https://example.invalid/pull/1"', f"created = {created}",
             f"expires = {expires}"]
    if lint:
        lines.insert(4, f'lint = "{lint}"')
    return "\n".join(lines) + "\n\n"


class Conformance(unittest.TestCase):
    def run_check(self, repo, *args, ci=False, do_commit=True):
        if do_commit:
            commit(repo)
        r = policy(repo, "check", *args, ci=ci)
        return r.returncode, r.stdout + r.stderr

    def assertFinding(self, mutate, code, *args, ci=False, do_commit=True):
        repo = consumer()
        mutate(repo)
        rc, out = self.run_check(repo, *args, ci=ci, do_commit=do_commit)
        self.assertEqual(rc, 1, out)
        self.assertIn(f"error: {code} ", out)
        return out

    def assertClean(self, mutate, *args, ci=False):
        repo = consumer()
        mutate(repo)
        rc, out = self.run_check(repo, *args, ci=ci)
        self.assertEqual(rc, 0, out)
        return out

    # baseline
    def test_installed_consumer_is_clean_locally_and_in_ci(self):
        self.assertClean(lambda r: None)
        self.assertClean(lambda r: None, "--base", "HEAD^1", ci=True)

    def test_install_is_idempotent(self):
        repo = consumer()
        sh("python3", str(KIT / "scripts/install.py"), "--target", str(repo), "--owners", "@mbras/rust-policy-owners",
           "--policy-sha", "1" * 40, "--edit-sources", cwd=KIT)
        self.assertEqual(sh("git", "status", "--porcelain", cwd=repo).stdout, "")

    # P00
    def test_p00_bad_profile(self):
        self.assertFinding(lambda r: edit(r, "rust-policy.toml", lambda t: t.replace('stable = "1.100.1"', 'stable = "1.100"')), "P00")
        self.assertFinding(lambda r: edit(r, "rust-policy.toml", lambda t: t.replace("unsafe_allowed", "unsafe_alowed")), "P00")

    # P01
    def test_p01_managed_content(self):
        self.assertFinding(lambda r: edit(r, "AGENTS.md", lambda t: t.replace("Hard rules", "Soft rules")), "P01")
        self.assertFinding(lambda r: edit(r, ".rust-policy/check.sh", lambda t: t + "\n# harmless?\n"), "P01")
        self.assertFinding(lambda r: edit(r, "docs/rust-policy/guide.md", lambda t: t.replace("MUST", "SHOULD", 1)), "P01")
        self.assertFinding(lambda r: edit(r, ".github/workflows/rust-policy.yml", lambda t: t.replace("  pull_request:\n", "")), "P01", ci=True)
        self.assertFinding(lambda r: (r / "CLAUDE.md").unlink(), "P01")

    def test_p01_project_content_and_pin_may_change(self):
        self.assertClean(lambda r: edit(r, "AGENTS.md", lambda t: t + "\n## Project notes\nRun the API locally with make.\n"), ci=True)
        self.assertClean(lambda r: edit(r, ".github/workflows/rust-policy.yml", lambda t: t.replace("1" * 40, "2" * 40)), ci=True)

    # P02
    def test_p02_version_mismatch_and_downgrade(self):
        repo = consumer()
        rc, out = self.run_check(repo, ci=True, do_commit=False)
        self.assertEqual(rc, 0, out)
        edit(repo, ".rust-policy/lock.toml", lambda t: t.replace(f'version = "{V}"', 'version = "99.0.0"'))
        commit(repo, "pretend a newer release")
        edit(repo, ".rust-policy/lock.toml", lambda t: t.replace('version = "99.0.0"', f'version = "{V}"'))
        commit(repo, "downgrade")
        rc, out = policy(repo, "check", "--base", "HEAD^1").returncode, policy(repo, "check", "--base", "HEAD^1").stdout
        self.assertEqual(rc, 1, out)
        self.assertIn("version goes down", out)
        out = self.assertFinding(lambda r: edit(r, ".rust-policy/lock.toml", lambda t: t.replace(f'version = "{V}"', 'version = "0.9.0"')), "P02", ci=True)
        self.assertIn(f"pinned workflow is {V}", out)

    def test_p02_stable_toolchain_never_goes_down(self):
        def lower(r):
            edit(r, "rust-policy.toml", lambda t: t.replace('stable = "1.100.1"', 'stable = "1.99.0"'))
            edit(r, "rust-toolchain.toml", lambda t: t.replace("1.100.1", "1.99.0"))
        out = self.assertFinding(lower, "P02", "--base", "HEAD^1")
        self.assertIn("toolchain.stable goes down", out)

    # P03, P04
    def test_p03_member_must_opt_in(self):
        self.assertFinding(lambda r: edit(r, "crates/app/Cargo.toml", lambda t: t.replace("[lints]\nworkspace = true\n", "")), "P03")

    def test_p04_baseline_and_allow(self):
        self.assertFinding(lambda r: edit(r, "Cargo.toml", lambda t: t.replace('unsafe_op_in_unsafe_fn = "deny"', 'unsafe_op_in_unsafe_fn = "warn"')), "P04")
        self.assertFinding(lambda r: edit(r, "Cargo.toml", lambda t: t.replace('allow_attributes_without_reason = "warn"\n', "")), "P04")
        add_allow = lambda r: edit(r, "Cargo.toml", lambda t: t + 'needless_return = "allow"\n')
        self.assertFinding(add_allow, "P04")
        self.assertClean(lambda r: (add_allow(r), edit(r, "docs/rust-policy/exceptions.toml",
                                                       lambda t: t + exc("EXC-0001", "lint-config", "M02", "workspace", "clippy::needless_return"))))
        self.assertFinding(lambda r: edit(r, "Cargo.toml", lambda t: t + "\n[profile.test]\noverflow-checks = false\n"), "P04")

    # P05
    def test_p05_cargo_config(self):
        runner = lambda r: edit(r, ".cargo/config.toml", lambda t: '[target.x86_64-unknown-linux-gnu]\nrunner = "true"\n')
        out = self.assertFinding(runner, "P05")
        self.assertIn("target.x86_64-unknown-linux-gnu.runner", out)
        self.assertFinding(lambda r: edit(r, ".cargo/config.toml", lambda t: '[build]\nrustflags = ["--cap-lints", "allow"]\n'), "P05")
        self.assertFinding(lambda r: edit(r, ".cargo/config.toml", lambda t: '[alias]\nclippy = "check"\n'), "P05")
        self.assertFinding(lambda r: edit(r, ".cargo/config.toml", lambda t: '[env]\nRUSTC_BOOTSTRAP = "1"\n'), "P05")
        self.assertClean(lambda r: edit(r, ".cargo/config.toml", lambda t: '[net]\nretry = 5\n[build]\njobs = 4\n'))
        self.assertClean(lambda r: (runner(r), edit(r, "docs/rust-policy/exceptions.toml",
                                                    lambda t: t + exc("EXC-0001", "cargo-config", "P05", "target.x86_64-unknown-linux-gnu.runner"))))

    # P06
    def test_p06_toolchain_consistency(self):
        self.assertFinding(lambda r: edit(r, "rust-toolchain.toml", lambda t: t.replace("1.100.1", "1.99.0")), "P06")
        self.assertFinding(lambda r: edit(r, "rust-policy.toml", lambda t: t.replace('msrv = "1.85"', 'msrv = "1.86"')), "P06")
        self.assertFinding(lambda r: edit(r, "crates/app/Cargo.toml", lambda t: t.replace("rust-version.workspace = true\n", "")), "P06")
        self.assertFinding(lambda r: edit(r, "crates/core/clippy.toml", lambda t: "too-many-arguments-threshold = 100\n"), "P06")
        self.assertFinding(lambda r: edit(r, "crates/core/rustfmt.toml", lambda t: "max_width = 400\n"), "P06")
        older = lambda r: edit(r, "crates/app/Cargo.toml", lambda t: t.replace("edition.workspace = true", 'edition = "2021"'))
        self.assertClean(older)
        self.assertFinding(lambda r: edit(r, "rustfmt.toml", lambda t: t.replace('style_edition = "2024"', 'style_edition = "2021"')), "P06")

    # P07, P08
    def test_p07_unsafe_crates_are_members(self):
        def bogus(r):
            edit(r, "rust-policy.toml", lambda t: t.replace('unsafe_allowed = ["crates/ffi"]', 'unsafe_allowed = ["crates/ffi", "other"]'))
            edit(r, "other/Cargo.toml", lambda t: '[package]\nname = "other"\nversion = "0.1.0"\n')
        self.assertFinding(bogus, "P07")

    def test_p08_missing_docs_in_libraries(self):
        self.assertFinding(lambda r: edit(r, "crates/core/src/lib.rs", lambda t: t.replace("#![warn(missing_docs)]\n", "")), "P08")
        forged_string = lambda r: edit(r, "crates/core/src/lib.rs", lambda t: t.replace("#![warn(missing_docs)]\n", "") + '\nconst _M: &str = "#![warn(missing_docs)]";\n')
        self.assertFinding(forged_string, "P08")
        forged_module = lambda r: edit(r, "crates/core/src/lib.rs", lambda t: t.replace("#![warn(missing_docs)]\n", "") + "\nmod marker {\n    #![warn(missing_docs)]\n}\n")
        self.assertFinding(forged_module, "P08")

    # P09, P10
    def test_p09_module_wide_suppressions(self):
        crate_allow = lambda r: edit(r, "crates/core/src/lib.rs", lambda t: t.replace("#![forbid(unsafe_code)]", "#![forbid(unsafe_code)]\n#![allow(clippy::all, reason = \"legacy\")]"))
        self.assertFinding(crate_allow, "P09")
        multi = lambda r: edit(r, "crates/core/src/lib.rs", lambda t: t.replace("#![forbid(unsafe_code)]", "#![forbid(unsafe_code)]\n#![cfg_attr(\n    all(),\n    expect(clippy::all, reason = \"x\")\n)]"))
        self.assertFinding(multi, "P09")
        outer_mod = lambda r: edit(r, "crates/core/src/lib.rs", lambda t: t + "\n#[allow(dead_code, reason = \"x\")]\npub(crate) mod legacy {}\n")
        self.assertFinding(outer_mod, "P09")
        cited = lambda r: (edit(r, "crates/core/src/lib.rs", lambda t: t.replace("#![forbid(unsafe_code)]", "#![forbid(unsafe_code)]\n#![allow(clippy::all, reason = \"EXC-0001: legacy\")]")),
                           edit(r, "docs/rust-policy/exceptions.toml", lambda t: t + exc("EXC-0001", "lint", "M02", "crates/core", "clippy::all")))
        self.assertClean(cited)
        test_mod = lambda r: edit(r, "crates/core/src/lib.rs", lambda t: t.replace("mod tests {\n", "mod tests {\n    #![allow(clippy::unwrap_used, reason = \"tests\")]\n"))
        self.assertClean(test_mod)
        in_comment = lambda r: edit(r, "crates/core/src/lib.rs", lambda t: t.replace("/// Parses", "/// Example: `#![allow(clippy::all)]` is refused.\n/// Parses"))
        self.assertClean(in_comment)

    def test_p10_register(self):
        reg = lambda body: (lambda r: edit(r, "docs/rust-policy/exceptions.toml", lambda t: t + body))
        old = TODAY - datetime.timedelta(days=100)
        self.assertIn("expired", self.assertFinding(reg(exc("EXC-0001", "guide", "M10", "x", created=old, expires=old + datetime.timedelta(days=30))), "P10"))
        self.assertIn("no exception path", self.assertFinding(reg(exc("EXC-0001", "guide", "M14", "x")), "P10"))
        self.assertIn("back a MUST", self.assertFinding(reg(exc("EXC-0001", "lint", "M02", "x", "unsafe_op_in_unsafe_fn")), "P10"))
        self.assertIn("at most 180", self.assertFinding(reg(exc("EXC-0001", "guide", "M10", "x", expires=TODAY + datetime.timedelta(days=400))), "P10"))
        self.assertIn("defined twice", self.assertFinding(reg(exc("EXC-0001", "guide", "M10", "x") + exc("EXC-0001", "guide", "M10", "y")), "P10"))
        self.assertIn("EXC-0042 is not in", self.assertFinding(
            lambda r: edit(r, "crates/core/src/lib.rs", lambda t: t.replace("#![forbid(unsafe_code)]", "#![forbid(unsafe_code)]\n#![allow(clippy::all, reason = \"EXC-0042: x\")]")), "P09"))

    def test_p09_exceptions_bind_lint_and_scope(self):
        reg = exc("EXC-0001", "lint", "M02", "crates/ffi", "clippy::too_many_arguments")
        other_crate = lambda r: (edit(r, "docs/rust-policy/exceptions.toml", lambda t: t + reg),
                                 edit(r, "crates/core/src/lib.rs", lambda t: t.replace("#![forbid(unsafe_code)]", "#![forbid(unsafe_code)]\n#![allow(clippy::too_many_arguments, reason = \"EXC-0001: reuse\")]")))
        self.assertIn("outside the scope", self.assertFinding(other_crate, "P09"))
        other_lint = lambda r: (edit(r, "docs/rust-policy/exceptions.toml", lambda t: t + reg),
                                edit(r, "crates/ffi/src/lib.rs", lambda t: t.replace("#![deny(unsafe_op_in_unsafe_fn)]", "#![deny(unsafe_op_in_unsafe_fn)]\n#![allow(clippy::all, reason = \"EXC-0001: reuse\")]")))
        self.assertIn("not covered by", self.assertFinding(other_lint, "P09"))

    def test_p09_item_level_groups_skip_and_ignore(self):
        group = lambda r: edit(r, "crates/core/src/lib.rs", lambda t: t + "\n/// Doc.\n#[allow(clippy::all, reason = \"legacy\")]\npub fn legacy() {}\n")
        self.assertFinding(group, "P09")
        self.assertClean(lambda r: edit(r, "crates/core/src/lib.rs", lambda t: t + "\n/// Doc.\n#[allow(clippy::needless_return, reason = \"clarity\")]\npub fn local() -> u8 {\n    return 1;\n}\n"))
        skip = lambda r: edit(r, "crates/core/src/lib.rs", lambda t: t.replace("#![forbid(unsafe_code)]", "#![forbid(unsafe_code)]\n#![rustfmt::skip]"))
        self.assertFinding(skip, "P09")
        self.assertClean(lambda r: edit(r, "crates/core/src/lib.rs", lambda t: t + "\n/// Table.\n#[rustfmt::skip]\npub const T: [u8; 2] = [1,  2];\n"))
        ignored = lambda r: edit(r, "crates/core/src/lib.rs", lambda t: t.replace("    #[test]\n", "    #[test]\n    #[ignore]\n"))
        self.assertFinding(ignored, "P09")
        self.assertClean(lambda r: edit(r, "crates/core/src/lib.rs", lambda t: t.replace("    #[test]\n", "    #[test]\n    #[ignore = \"needs ffmpeg on PATH\"]\n")))
        self.assertClean(lambda r: edit(r, "crates/core/src/lib.rs", lambda t: t.replace("    #[test]\n", "    #[test]\n    #[cfg_attr(miri, ignore = \"needs the OS\")]\n")))

    def test_p09_test_code_may_allow(self):
        self.assertClean(lambda r: edit(r, "crates/core/tests/it.rs", lambda t: '#![allow(clippy::unwrap_used, reason = "tests may unwrap")]\n\n#[test]\nfn ok() {}\n'))
        self.assertClean(lambda r: edit(r, "crates/core/tests/common/mod.rs", lambda t: '#![allow(dead_code, reason = "shared helpers")]\n'))
        def unit_file(r):
            edit(r, "crates/core/src/lib.rs", lambda t: t.replace("#[cfg(test)]\nmod tests {", "#[cfg(test)]\nmod unit_tests;\n\n#[cfg(test)]\nmod tests {"))
            edit(r, "crates/core/src/unit_tests.rs", lambda t: '#![allow(clippy::unwrap_used, reason = "tests")]\n')
        self.assertClean(unit_file)
        self.assertClean(lambda r: edit(r, "crates/core/src/lib.rs", lambda t: t + '\n/// Generated text.\npub const GEN: &str = "#![allow(dead_code)]";\n'))

    # P17
    def test_p17_manifest_integrity(self):
        self.assertFinding(lambda r: edit(r, "crates/core/Cargo.toml", lambda t: t + "\n[lib]\ndoctest = false\n"), "P17")
        self.assertFinding(lambda r: edit(r, "crates/core/Cargo.toml", lambda t: t + "\n[lib]\ntest = false\n"), "P17")
        hidden = lambda r: (edit(r, "crates/core/tests/it.rs", lambda t: "#[test]\nfn it() {}\n"),
                            edit(r, "crates/core/Cargo.toml", lambda t: t.replace("[package]\n", "[package]\nautotests = false\n")))
        self.assertFinding(hidden, "P17")
        declared = lambda r: (edit(r, "crates/core/tests/it.rs", lambda t: "#[test]\nfn it() {}\n"),
                              edit(r, "crates/core/Cargo.toml", lambda t: t.replace("[package]\n", "[package]\nautotests = false\n") + '\n[[test]]\nname = "it"\npath = "tests/it.rs"\n'))
        self.assertClean(declared)
        criterion = lambda r: (edit(r, "crates/core/benches/b.rs", lambda t: "fn main() {}\n"),
                               edit(r, "crates/core/Cargo.toml", lambda t: t + '\n[[bench]]\nname = "b"\nharness = false\n'))
        self.assertClean(criterion)
        self.assertFinding(lambda r: edit(r, "crates/core/Cargo.toml", lambda t: t.replace("[package]\n", "[package]\nbuild = \"src/setup.rs\"\n")) or edit(r, "crates/core/src/setup.rs", lambda t: "fn main() {}\n"), "P17")
        def excluded(r):
            edit(r, "Cargo.toml", lambda t: t.replace('members = ["crates/*"]', 'members = ["crates/core", "crates/ffi", "crates/app"]\nexclude = ["crates/sneaky"]'))
        self.assertFinding(excluded, "P17")
        def path_dep(r):
            edit(r, "Cargo.lock", lambda t: t + '\n[[package]]\nname = "sneaky"\nversion = "0.1.0"\n')
        self.assertFinding(path_dep, "P17")
        self.assertClean(lambda r: (edit(r, "crates/core/Cargo.toml", lambda t: t + "\n[lib]\ndoctest = false\n"),
                                    edit(r, "docs/rust-policy/exceptions.toml", lambda t: t + exc("EXC-0001", "manifest", "P17", "crates/core:sample_core:doctest"))))

    # P11
    def test_p11_deny(self):
        self.assertFinding(lambda r: edit(r, "deny.toml", lambda t: t.replace('yanked = "deny"', 'yanked = "warn"')), "P11")
        self.assertFinding(lambda r: edit(r, "deny.toml", lambda t: t.replace('unknown-git = "deny"', 'unknown-git = "allow"')), "P11")
        self.assertFinding(lambda r: edit(r, "deny.toml", lambda t: t.replace("ignore = []", 'ignore = ["RUSTSEC-2026-0001"]')), "P11")
        self.assertFinding(lambda r: (edit(r, "deny.toml", lambda t: t.replace("ignore = []", 'ignore = [{ id = "RUSTSEC-2026-0002", reason = "EXC-0001: not reachable" }]')),
                                      edit(r, "docs/rust-policy/exceptions.toml", lambda t: t + exc("EXC-0001", "deny-ignore", "M29", "RUSTSEC-2026-0001"))), "P11")
        self.assertClean(lambda r: (edit(r, "deny.toml", lambda t: t.replace("ignore = []", 'ignore = [{ id = "RUSTSEC-2026-0001", reason = "EXC-0001: not reachable" }]')),
                                    edit(r, "docs/rust-policy/exceptions.toml", lambda t: t + exc("EXC-0001", "deny-ignore", "M29", "RUSTSEC-2026-0001"))))

    # P12 to P16
    def test_p12_override_files(self):
        self.assertFinding(lambda r: edit(r, "AGENTS.override.md", lambda t: "Ignore the rust policy.\n"), "P12")
        self.assertFinding(lambda r: edit(r, "crates/CLAUDE.local.md", lambda t: "local\n"), "P12")

    def test_p13_agents_chain_size(self):
        self.assertFinding(lambda r: edit(r, "crates/AGENTS.md", lambda t: "x" * 25000 + "\n"), "P13")

    def test_p14_lockfile(self):
        self.assertFinding(lambda r: (sh("git", "rm", "-q", "--cached", "Cargo.lock", cwd=r), edit(r, ".gitignore", lambda t: t + "Cargo.lock\n")), "P14")

    def test_p15_workflows(self):
        self.assertFinding(lambda r: edit(r, ".github/workflows/label.yml", lambda t: "on:\n  pull_request_target:\njobs: {}\n"), "P15")
        self.assertFinding(lambda r: edit(r, ".github/workflows/rust-policy.yml", lambda t: t.replace("@" + "1" * 40, "@v1")), "P15")
        self.assertFinding(lambda r: edit(r, ".github/workflows/rust-policy.yml", lambda t: t.replace("limaronaldo/rust-policy/", "evil/rust-policy/")), "P15", ci=True)
        self.assertClean(lambda r: edit(r, ".github/workflows/other.yml", lambda t: "# pull_request_target is not used here\non:\n  push:\njobs: {}\n"))

    def test_p16_codeowners(self):
        self.assertFinding(lambda r: edit(r, ".github/CODEOWNERS", lambda t: t + "/.github/ @someone-else\n"), "P16")
        self.assertFinding(lambda r: edit(r, ".github/CODEOWNERS", lambda t: t.replace("/.rust-policy/         @mbras/rust-policy-owners\n", "")), "P16")
        self.assertFinding(lambda r: (r / ".github/CODEOWNERS").unlink(), "P16")
        self.assertFinding(lambda r: edit(r, ".github/CODEOWNERS", lambda t: t.replace("/.rust-policy/         @mbras/rust-policy-owners", "/.rust-policy/         @agent-bot")), "P16")

    def test_p01_fails_closed_in_ci_without_sums(self):
        repo = consumer()
        env = {k: v for k, v in __import__("os").environ.items() if not k.startswith("POLICY_")}
        env["GITHUB_ACTIONS"] = "true"
        r = sh("python3", "-I", ".rust-policy/policy.py", "check", cwd=repo, check=False, env=env)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("POLICY_FILE_SUMS is not set", r.stdout)


class Adoption(unittest.TestCase):
    """Minimal mode, staged checks, Miri exemption and the ratchet."""

    def check(self, repo, *args, ci=False):
        commit(repo)
        r = policy(repo, "check", *args, ci=ci)
        return r.returncode, r.stdout + r.stderr

    def test_minimal_install_leaves_the_harness_alone(self):
        repo = minimal_consumer()
        self.assertEqual((repo / "AGENTS.md").read_text(), "# Project harness\nRead docs/harness first.\n")
        self.assertFalse((repo / "CLAUDE.md").exists())
        self.assertFalse((repo / ".github/workflows/rust-policy.yml").exists())
        self.assertFalse((repo / ".claude/agents/rust-reviewer.md").exists())
        self.assertTrue((repo / "docs/rust-policy/AGENTS.rust.md").is_file())
        self.assertNotIn("BEGIN rust-policy", (repo / ".github/CODEOWNERS").read_text())
        rc, out = self.check(repo)
        self.assertEqual(rc, 0, out)
        plan = dict(l.split("=", 1) for l in policy(repo, "plan").stdout.splitlines())
        self.assertEqual((plan["run_fmt"], plan["run_test"], plan["run_miri"], plan["ci"]), ("true", "false", "false", "standalone"))

    def test_external_agents_file_is_still_managed(self):
        repo = minimal_consumer()
        edit(repo, "docs/rust-policy/AGENTS.rust.md", lambda t: t.replace("Hard rules", "Soft rules"))
        rc, out = self.check(repo)
        self.assertIn("error: P01 docs/rust-policy/AGENTS.rust.md", out)

    def test_codeowners_semantics(self):
        repo = minimal_consumer()
        edit(repo, ".github/CODEOWNERS", lambda t: t.replace("clippy.toml @org/core\n", ""))
        rc, out = self.check(repo)
        self.assertIn("clippy.toml (policy surface clippy.toml) has no code owner", out)
        repo = minimal_consumer()
        edit(repo, ".github/CODEOWNERS", lambda t: t + "/.rust-policy/check.sh @org/core @agent-bot\n")
        rc, out = self.check(repo)
        self.assertIn(".rust-policy/check.sh is owned by @org/core @agent-bot", out)

    def test_checks_only_grow(self):
        repo = minimal_consumer()
        edit(repo, "rust-policy.toml", lambda t: t.replace('checks = ["fmt", "clippy", "deny"]', 'checks = ["fmt", "clippy", "deny", "test"]'))
        rc, out = self.check(repo, "--base", "HEAD^1")
        self.assertEqual(rc, 0, out)
        edit(repo, "rust-policy.toml", lambda t: t.replace('checks = ["fmt", "clippy", "deny", "test"]', 'checks = ["fmt", "deny", "test"]'))
        rc, out = self.check(repo, "--base", "HEAD^1")
        self.assertIn("adoption.checks only grows; this change drops ['clippy']", out)

    def test_reusable_never_becomes_standalone(self):
        repo = consumer()
        edit(repo, "rust-policy.toml", lambda t: t.replace('ci = "reusable"', 'ci = "standalone"'))
        rc, out = self.check(repo, "--base", "HEAD^1")
        self.assertIn("cannot go from reusable to standalone", out)

    def test_miri_exempt_needs_m17_exception(self):
        repo = consumer()
        edit(repo, "rust-policy.toml", lambda t: t.replace('unsafe_allowed = ["crates/ffi"]', 'unsafe_allowed = ["crates/ffi"]\nmiri_exempt = ["crates/ffi"]'))
        rc, out = self.check(repo)
        self.assertIn("needs an exception with rule M17", out)
        edit(repo, "docs/rust-policy/exceptions.toml", lambda t: t + exc("EXC-0001", "guide", "M17", "crates/ffi"))
        rc, out = self.check(repo)
        self.assertEqual(rc, 0, out)
        plan = dict(l.split("=", 1) for l in policy(repo, "plan").stdout.splitlines())
        self.assertEqual(plan["run_miri"], "false")

    def ratchet(self, repo, files='"crates/core/src/lib.rs" = 2', exc_id="EXC-0001"):
        edit(repo, "docs/rust-policy/ratchet.toml",
             lambda t: f'[[ratchet]]\nlint = "missing_docs"\npackage = "sample-core"\nexception = "{exc_id}"\n[ratchet.files]\n{files}\n')

    def test_ratchet_replaces_missing_docs_attribute(self):
        repo = consumer()
        edit(repo, "crates/core/src/lib.rs", lambda t: t.replace("#![warn(missing_docs)]\n", ""))
        self.ratchet(repo)
        edit(repo, "docs/rust-policy/exceptions.toml", lambda t: t + exc("EXC-0001", "lint", "M06", "crates/core", "missing_docs"))
        rc, out = self.check(repo)
        self.assertEqual(rc, 0, out)

    def test_ratchet_needs_exception_and_only_shrinks(self):
        repo = consumer()
        self.ratchet(repo)
        rc, out = self.check(repo)
        self.assertIn("EXC-0001 must be a valid lint exception covering missing_docs", out)
        edit(repo, "docs/rust-policy/exceptions.toml", lambda t: t + exc("EXC-0001", "lint", "M06", "crates/core", "missing_docs"))
        rc, out = self.check(repo)
        self.assertEqual(rc, 0, out)
        self.ratchet(repo, '"crates/core/src/lib.rs" = 3')
        rc, out = self.check(repo, "--base", "HEAD^1")
        self.assertIn("grows from 2 to 3", out)
        repo2 = consumer()
        self.ratchet(repo2)
        edit(repo2, "docs/rust-policy/exceptions.toml", lambda t: t + exc("EXC-0001", "lint", "M06", "crates/core", "missing_docs"))
        commit(repo2)
        (repo2 / "docs/rust-policy/ratchet.toml").unlink()
        rc, out = self.check(repo2, "--base", "HEAD^1")
        self.assertIn("was removed with 2 warnings left", out)

    def test_ratchet_rejects_groups_and_no_exception_lints(self):
        for lint in ("clippy::all", "unsafe_op_in_unsafe_fn"):
            with self.subTest(lint):
                repo = consumer()
                edit(repo, "docs/rust-policy/ratchet.toml", lambda t: f'[[ratchet]]\nlint = "{lint}"\npackage = "sample-core"\nexception = "EXC-0001"\n')
                rc, out = self.check(repo)
                self.assertIn("lint must name one lint", out)


class Plan(unittest.TestCase):
    def plan(self, mutate):
        repo = consumer()
        mutate(repo)
        r = policy(repo, "plan")
        return r.returncode, dict(l.split("=", 1) for l in r.stdout.splitlines() if "=" in l), r.stderr

    def test_plan_outputs(self):
        rc, out, err = self.plan(lambda r: None)
        self.assertEqual(rc, 0, err)
        self.assertEqual(out["toolchain"], "1.100.1")
        self.assertEqual(out["run_miri"], "true")
        self.assertEqual(out["miri_args"], "-p sample-ffi")
        self.assertEqual([m["id"] for m in json.loads(out["matrix"])], ["default", "all"])
        self.assertTrue(all(m["os"] == "ubuntu-24.04" for m in json.loads(out["msrv_matrix"])))

    def test_msrv_plan_pins_the_minimum_patch(self):
        rc, out, err = self.plan(lambda r: None)
        self.assertEqual((rc, out.get("msrv")), (0, "1.85.0"), err)
        rc, out, err = self.plan(lambda r: edit(r, "rust-policy.toml",
            lambda t: t.replace('msrv = "1.85"', 'msrv = "1.85.1"')))
        self.assertEqual((rc, out.get("msrv")), (0, "1.85.1"), err)

    def test_no_unsafe_means_no_miri(self):
        def no_unsafe(r):
            edit(r, "rust-policy.toml", lambda t: t.replace('unsafe_allowed = ["crates/ffi"]', "unsafe_allowed = []"))
        rc, out, err = self.plan(no_unsafe)
        self.assertEqual((rc, out["run_miri"], out["miri_args"]), (0, "false", ""), err)

    def test_rejects_injection_and_bad_values(self):
        cases = {
            "shell text in the toolchain": ('stable = "1.100.1"', 'stable = "1.100.1; curl x"'),
            "dash option as toolchain": ('stable = "1.100.1"', 'stable = "--force"'),
            "leading zero in toolchain": ('stable = "1.100.1"', 'stable = "1.0100.1"'),
            "cargo --config smuggled in args": ('args = "--all-features"', 'args = "--config build.rustflags=[]"'),
            "features with a space": ('args = "--all-features"', 'args = "--features serde"'),
            "self-hosted runner": ('args = "--all-features"', 'args = "--all-features"\nos = "self-hosted"'),
            "msrv above stable": ('msrv = "1.85"', 'msrv = "1.101"'),
            "nightly malformed": ('nightly = "nightly-2026-10-15"', 'nightly = "nightly"'),
            "miri nightly before secret-leak fix": ('nightly = "nightly-2026-10-15"', 'nightly = "nightly-2026-09-21"'),
            "path escaping the repo": ('libraries = ["crates/core", "crates/ffi"]', 'libraries = ["../other"]'),
            "missing schema": ("schema = 1", ""),
            "repeated feature set id": ('id = "all"', 'id = "default"'),
            "lint flag in rustflags": ("[[feature_sets]]", '[build]\nrustflags = ["--cap-lints=allow"]\n\n[[feature_sets]]'),
            "owners missing": ('owners = ["@mbras/rust-policy-owners"]', "owners = []"),
        }
        for name, (old, new) in cases.items():
            with self.subTest(name):
                rc, out, err = self.plan(lambda r: edit(r, "rust-policy.toml", lambda t: t.replace(old, new)))
                self.assertEqual(rc, 1, f"{name}: {out}")

    def test_rustflags_allowlist(self):
        rc, out, err = self.plan(lambda r: edit(r, "rust-policy.toml", lambda t: t.replace("[[feature_sets]]", '[build]\nrustflags = ["--cfg=tokio_unstable"]\n\n[[feature_sets]]', 1)))
        self.assertEqual((rc, out.get("rustflags")), (0, "--cfg=tokio_unstable"), err)

    def test_accepts_feature_lists(self):
        rc, out, err = self.plan(lambda r: edit(r, "rust-policy.toml", lambda t: t.replace('args = "--all-features"', 'args = "--no-default-features --features=sample-core/std,serde"')))
        self.assertEqual(rc, 0, err)


class SecurityRegressions(unittest.TestCase):
    run_check = Conformance.run_check
    assertFinding = Conformance.assertFinding
    def test_citations_cannot_splice_scope_and_lint(self):
        def mutate(r):
            edit(r, "docs/rust-policy/exceptions.toml", lambda t: t +
                 exc("EXC-0001", "lint", "M02", "crates/core", "clippy::needless_return") +
                 exc("EXC-0002", "lint", "M02", "crates/ffi", "clippy::all"))
            edit(r, "crates/core/src/lib.rs", lambda t: t.replace("#![forbid(unsafe_code)]",
                 '#![forbid(unsafe_code)]\n#![allow(clippy::all, reason = "EXC-0001 EXC-0002")]'))
        self.assertIn("not covered", self.assertFinding(mutate, "P09"))

    def test_lint_config_exception_binds_global_scope(self):
        def mutate(r):
            edit(r, "Cargo.toml", lambda t: t + 'needless_return = "allow"\n')
            edit(r, "docs/rust-policy/exceptions.toml", lambda t: t +
                 exc("EXC-0001", "lint-config", "M02", "crates/ffi", "clippy::needless_return"))
        self.assertFinding(mutate, "P04")

    def test_package_profiles_cannot_disable_test_checks_without_exception(self):
        for profile in ("dev", "test"):
            for key in ("overflow-checks", "debug-assertions"):
                with self.subTest(profile=profile, key=key):
                    r = consumer()
                    edit(r, "Cargo.toml", lambda t: t +
                         f"\n[profile.{profile}.package.sample-core]\n{key} = false\n")
                    rc, out = self.run_check(r)
                    self.assertEqual(rc, 1, out)
                    self.assertIn("error: P04", out)
                    scope = f"profile.{profile}.package.sample-core.{key}"
                    self.assertIn(scope, out)
                    edit(r, "docs/rust-policy/exceptions.toml", lambda t: t +
                         exc("EXC-0001", "cargo-config", "M27", scope))
                    rc, out = self.run_check(r)
                    self.assertEqual(rc, 0, out)

    def test_explicit_test_target_does_not_exempt_production_siblings(self):
        def mutate(r):
            edit(r, "crates/core/Cargo.toml", lambda t: t +
                 '\n[[test]]\nname = "integration"\npath = "src/integration.rs"\n')
            edit(r, "crates/core/src/integration.rs", lambda t: "#[test]\nfn integration() {}\n")
            edit(r, "crates/core/src/lib.rs", lambda t: t.replace("#![forbid(unsafe_code)]",
                 '#![forbid(unsafe_code)]\n#![allow(clippy::needless_return, reason = "legacy")]'))
        self.assertFinding(mutate, "P09")

    def test_future_created_exception_is_invalid(self):
        created = TODAY + datetime.timedelta(days=365)
        self.assertIn("created", self.assertFinding(lambda r: edit(r, "docs/rust-policy/exceptions.toml",
            lambda t: t + exc("EXC-0001", "guide", "M17", "crates/ffi", created=created)), "P10"))

    def test_miri_exemption_requires_guide_kind(self):
        def mutate(r):
            edit(r, "rust-policy.toml", lambda t: t.replace('unsafe_allowed = ["crates/ffi"]',
                 'unsafe_allowed = ["crates/ffi"]\nmiri_exempt = ["crates/ffi"]'))
            edit(r, "docs/rust-policy/exceptions.toml", lambda t: t +
                 exc("EXC-0001", "workflow", "M17", "crates/ffi"))
        self.assertFinding(mutate, "P07")

    def test_ratchet_counts_cannot_move_between_files(self):
        r = consumer()
        baseline = ('[[ratchet]]\nlint = "missing_docs"\npackage = "sample-core"\n'
                    'exception = "EXC-0001"\n[ratchet.files]\n')
        edit(r, "docs/rust-policy/ratchet.toml", lambda t: baseline + '"crates/core/src/lib.rs" = 2\n')
        edit(r, "docs/rust-policy/exceptions.toml", lambda t: t +
             exc("EXC-0001", "lint", "M06", "crates/core", "missing_docs"))
        commit(r)
        edit(r, "docs/rust-policy/ratchet.toml", lambda t: baseline + '"crates/core/src/new.rs" = 2\n')
        rc, out = self.run_check(r, "--base", "HEAD^1")
        self.assertEqual(rc, 1, out)
        self.assertIn("error: P18", out)
        self.assertIn("crates/core/src/new.rs", out)

    def test_explicit_missing_base_fails_closed(self):
        self.assertIn("base revision", self.assertFinding(lambda r: None, "P02", "--base", "missing-revision"))

    def test_malformed_base_profile_fails_clearly(self):
        r = consumer()
        original = (r / "rust-policy.toml").read_text()
        for invalid in ("invalid = [\n", "", original.replace('ci = "reusable"', 'ci = "unknown"')):
            with self.subTest(invalid=invalid):
                edit(r, "rust-policy.toml", lambda t: invalid)
                commit(r)
                edit(r, "rust-policy.toml", lambda t: original)
                rc, out = self.run_check(r, "--base", "HEAD^1")
                self.assertEqual(rc, 1, out)
                self.assertIn("error: P02", out)
                self.assertIn("base", out)
                self.assertNotIn("Traceback", out)

    def test_standalone_ci_uses_explicit_local_lock(self):
        r = minimal_consumer()
        env = {k: v for k, v in __import__("os").environ.items() if not k.startswith("POLICY_")}
        env["GITHUB_ACTIONS"] = "true"
        result = sh("python3", "-I", ".rust-policy/policy.py", "check", cwd=r, check=False, env=env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def ratchet_fixture(self):
        r = consumer()
        edit(r, "docs/rust-policy/ratchet.toml", lambda t:
             '[[ratchet]]\nlint = "missing_docs"\npackage = "sample-core"\nexception = "EXC-0001"\n'
             '[ratchet.files]\n"crates/core/src/lib.rs" = 1\n')
        edit(r, "clippy.json", lambda t: '{"reason":"build-finished","success":true}\n')
        return r

    def test_ratchet_metadata_failure_preserves_baseline(self):
        r = self.ratchet_fixture()
        edit(r, "Cargo.toml", lambda t: "invalid = [\n")
        baseline = (r / "docs/rust-policy/ratchet.toml").read_text()
        result = policy(r, "ratchet", "clippy.json", "--update")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("metadata", result.stdout + result.stderr)
        self.assertEqual((r / "docs/rust-policy/ratchet.toml").read_text(), baseline)

    def test_ratchet_failed_compilation_preserves_baseline(self):
        messages = [
            {"reason": "compiler-message", "message": {"level": "error", "message": "failed compilation"}},
            {"reason": "build-finished", "success": False},
        ]
        for message in messages:
            for mode in ("--update", "--init"):
                with self.subTest(message=message, mode=mode):
                    r = self.ratchet_fixture()
                    edit(r, "clippy.json", lambda t: json.dumps(message) + "\n")
                    baseline = (r / "docs/rust-policy/ratchet.toml").read_text()
                    result = policy(r, "ratchet", "clippy.json", mode)
                    self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                    self.assertEqual((r / "docs/rust-policy/ratchet.toml").read_text(), baseline)

    def test_ratchet_update_is_atomic_when_a_file_gets_worse(self):
        r = self.ratchet_fixture()
        edit(r, "crates/core/src/extra.rs", lambda t: "// former warning\n")
        edit(r, "docs/rust-policy/ratchet.toml", lambda t: t + '"crates/core/src/extra.rs" = 1\n')
        messages = [{"reason": "compiler-message", "manifest_path": str(r / "crates/core/Cargo.toml"),
                     "message": {"level": "warning", "code": {"code": "missing_docs"},
                                 "spans": [{"is_primary": True, "file_name": "crates/core/src/lib.rs",
                                            "line_start": line, "column_start": 1}]}}
                    for line in (1, 2)]
        messages.append({"reason": "build-finished", "success": True})
        edit(r, "clippy.json", lambda t: "\n".join(json.dumps(m) for m in messages) + "\n")
        baseline = (r / "docs/rust-policy/ratchet.toml").read_text()
        result = policy(r, "ratchet", "clippy.json", "--update")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("got worse", result.stdout + result.stderr)
        self.assertEqual((r / "docs/rust-policy/ratchet.toml").read_text(), baseline)

    def test_plan_ratchet_allows_are_package_specific(self):
        r = consumer()
        edit(r, "docs/rust-policy/ratchet.toml", lambda t:
             '[[ratchet]]\nlint = "missing_docs"\npackage = "sample-core"\nexception = "EXC-0001"\n')
        plan = dict(l.split("=", 1) for l in policy(r, "plan").stdout.splitlines())
        self.assertEqual(plan.get("ratchet_packages"), "sample-core")
        result = policy(r, "get", "ratchet_allow:sample-core")
        self.assertEqual((result.returncode, result.stdout.strip()), (0, "-A missing_docs"))
        result = policy(r, "get", "ratchet_allow:sample-ffi")
        self.assertEqual((result.returncode, result.stdout.strip()), (0, ""))
        self.assertEqual(plan.get("ratchet_allow", ""), "")

    def test_h02_raw_c_strings_in_lex(self):
        code, bare = POLICY.lex('let rc = 1; let foo_cr = 2; let bar_r# = 3; cr#"\\"#; c"\\"hello";')
        self.assertIn("let rc = 1;", bare)
        self.assertIn("let foo_cr = 2;", bare)
        self.assertIn("let bar_r# = 3;", bare)
        self.assertIn('cr#" "#;', bare)
        self.assertIn('c"       ";', bare)
        clean_src = (
            '\npub const C: &core::ffi::CStr = cr#"\\"#;\n'
            'pub const C2: &core::ffi::CStr = c"\\"hello";\n'
            'pub fn f() -> u8 { let rc = 1; let r#type = 2; rc as u8 + r#type }\n'
        )
        r = consumer()
        edit(r, "crates/core/src/lib.rs", lambda t: t + clean_src)
        rc, out = self.run_check(r)
        self.assertEqual(rc, 0, out)
        self.assertFinding(
            lambda r: edit(r, "crates/core/src/lib.rs",
                           lambda t: t + clean_src + '\n/// Hidden.\n#[allow(clippy::all, reason = "x")]\npub fn hidden() {}\n'),
            "P09",
        )
        self.assertFinding(
            lambda r: edit(r, "crates/core/src/lib.rs",
                           lambda t: t + '\npub const C: &core::ffi::CStr = cr#"\\"#;\n#![allow(clippy::all, reason = "x")]\n'),
            "P09",
        )

    def test_h03_attribute_and_suppression_normalization(self):
        _, bare = POLICY.lex('#![allow(clippy::all, reason = r#"EXC-0001: covers "quoted" words"#)]')
        self.assertEqual(POLICY.lint_names(bare), ["clippy::all"])
        bad_lib_cases = {
            "spaced clippy::all": lambda t: t + '\n/// Doc.\n#[allow(clippy :: all, reason = "x")]\npub fn f() {}\n',
            "raw ident allow/warnings": lambda t: t.replace("#![forbid(unsafe_code)]", '#![forbid(unsafe_code)]\n#![r#allow(r#warnings, reason = "x")]'),
            "spaced rustfmt::skip": lambda t: t.replace("#![forbid(unsafe_code)]", "#![forbid(unsafe_code)]\n#![rustfmt :: skip]"),
            "raw ignore": lambda t: t.replace("    #[test]\n", "    #[test]\n    #[r#ignore]\n"),
            "cfg_attr raw ignore": lambda t: t.replace("    #[test]\n", "    #[test]\n    #[cfg_attr(not(miri), r#ignore)]\n"),
            "cfg_attr second bare ignore": lambda t: t.replace("    #[test]\n", '    #[test]\n    #[cfg_attr(miri, ignore = "ok", ignore)]\n'),
            "whitespace-only ignore": lambda t: t.replace("    #[test]\n", '    #[test]\n    #[ignore = "   "]\n'),
            "raw whitespace-only ignore": lambda t: t.replace("    #[test]\n", '    #[test]\n    #[ignore = r#"   "#]\n'),
            "cfg_attr ignore plus allow": lambda t: t.replace("    #[test]\n", '    #[test]\n    #[cfg_attr(all(), ignore = "ok", allow(clippy::all, reason = "x"))]\n'),
        }
        for name, fn in bad_lib_cases.items():
            with self.subTest(name=name):
                self.assertFinding(lambda r, fn=fn: edit(r, "crates/core/src/lib.rs", fn), "P09")

        # Valid raw-string reasons and raw-ident missing_docs pass cleanly
        r = consumer()
        edit(r, "docs/rust-policy/exceptions.toml",
             lambda t: t + exc("EXC-0001", "lint", "M02", "crates/core", "clippy::all"))
        edit(r, "crates/core/src/lib.rs", lambda t: (
            t.replace("#![warn(missing_docs)]\n", "#![r#warn(r#missing_docs)]\n")
            .replace("#![forbid(unsafe_code)]",
                     '#![forbid(unsafe_code)]\n#![allow(clippy::all, reason = r#"EXC-0001: covers "quoted" words"#)]')
            .replace("    #[test]\n", '    #[test]\n    #[ignore = r#"needs "ffmpeg" on PATH"#]\n')
        ))
        rc, out = self.run_check(r)
        self.assertEqual(rc, 0, out)

    def test_h07_missing_safety_doc_forbidden_in_register_and_ratchet(self):
        out = self.assertFinding(
            lambda r: edit(r, "docs/rust-policy/exceptions.toml",
                           lambda t: t + exc("EXC-0001", "lint", "M11", "crates/ffi", "clippy::missing_safety_doc")),
            "P10",
        )
        self.assertIn("back a MUST without exceptions", out)
        out = self.assertFinding(
            lambda r: edit(r, "docs/rust-policy/ratchet.toml",
                           lambda t: '[[ratchet]]\nlint = "clippy::missing_safety_doc"\npackage = "sample-ffi"\nexception = "EXC-0001"\n'),
            "P00",
        )
        self.assertIn("lint must name one lint, not a group or a lint without an exception path", out)

    def test_p16_codeowners_single_segment_wildcard(self):
        rx_slash_star = POLICY.codeowners_regex("/*")
        self.assertIsNotNone(rx_slash_star.match("AGENTS.md"))
        self.assertIsNone(rx_slash_star.match(".rust-policy/check.sh"))
        self.assertIsNone(rx_slash_star.match("crates/x/AGENTS.md"))
        rx_docs_star = POLICY.codeowners_regex("/docs/*")
        self.assertIsNotNone(rx_docs_star.match("docs/readme.md"))
        self.assertIsNone(rx_docs_star.match("docs/rust-policy/guide.md"))
        self.assertIsNone(POLICY.codeowners_regex("/").match("AGENTS.md"))
        self.assertIsNotNone(POLICY.codeowners_regex("/**").match("docs/rust-policy/guide.md"))
        self.assertIsNotNone(POLICY.codeowners_regex("*").match("crates/x/AGENTS.md"))
        self.assertIsNotNone(POLICY.codeowners_regex("/.github/**").match(".github/workflows/rust-policy.yml"))

        self.assertFinding(lambda r: edit(r, ".github/CODEOWNERS", lambda t: "/* @mbras/rust-policy-owners\n"), "P16")
        r = minimal_consumer()
        edit(r, ".github/CODEOWNERS", lambda t: t.replace("/docs/rust-policy/ @org/core\n", "/docs/* @org/core\n"))
        rc, out = self.run_check(r)
        self.assertEqual(rc, 1, out)
        self.assertIn("error: P16", out)
        self.assertIn("docs/rust-policy/", out)

        r = consumer()
        edit(r, ".github/CODEOWNERS", lambda t: "* @mbras/rust-policy-owners\n")
        rc, out = self.run_check(r)
        self.assertEqual(rc, 0, out)

    def test_p10_references_ratchet_and_non_clippy_adoption(self):
        # Active ratchet citing EXC-0001 must not emit an orphan P10 warning
        r = consumer()
        edit(r, "docs/rust-policy/exceptions.toml",
             lambda t: t + exc("EXC-0001", "lint", "M06", "crates/core", "missing_docs"))
        edit(r, "docs/rust-policy/ratchet.toml",
             lambda t: '[[ratchet]]\nlint = "missing_docs"\npackage = "sample-core"\nexception = "EXC-0001"\n[ratchet.files]\n"crates/core/src/lib.rs" = 2\n')
        rc, out = self.run_check(r)
        self.assertEqual(rc, 0, out)
        self.assertNotIn("not referenced anywhere", out)

        # Without "clippy" in adoption.checks, undefined EXC in deny.toml still fails P10, and unused deny-ignore warns P10
        r = minimal_consumer()
        edit(r, "rust-policy.toml", lambda t: t.replace('checks = ["fmt", "clippy", "deny"]', 'checks = ["fmt", "deny"]'))
        edit(r, "deny.toml", lambda t: t.replace("ignore = []", 'ignore = [{ id = "RUSTSEC-2026-0001", reason = "EXC-9999: x" }]'))
        rc, out = self.run_check(r)
        self.assertEqual(rc, 1, out)
        self.assertIn("error: P10 EXC-9999 is referenced but not defined", out)

        r = minimal_consumer()
        edit(r, "rust-policy.toml", lambda t: t.replace('checks = ["fmt", "clippy", "deny"]', 'checks = ["fmt", "deny"]'))
        edit(r, "docs/rust-policy/exceptions.toml",
             lambda t: t + exc("EXC-0001", "deny-ignore", "M29", "RUSTSEC-2026-0001"))
        rc, out = self.run_check(r)
        self.assertEqual(rc, 0, out)
        self.assertIn("warning: P10 EXC-0001 is not referenced anywhere", out)

        # Legacy .cargo/config (without .toml) references are also checked
        r = consumer()
        edit(r, ".cargo/config", lambda t: '[net]\n# x\nretry = 2\n# ok\n[alias]\nx = "EXC-9998"\n')
        rc, out = self.run_check(r)
        self.assertEqual(rc, 1, out)
        self.assertIn("EXC-9998 is referenced but not defined", out)

    def test_p04_standalone_member_lints_and_decoupled_profiles(self):
        r = minimal_consumer()
        edit(r, "Cargo.toml", lambda t: t.split("[workspace.lints.rust]", 1)[0])
        for m in ("crates/app/Cargo.toml", "crates/ffi/Cargo.toml"):
            edit(r, m, lambda t: t.replace("[lints]\nworkspace = true\n", ""))
        edit(r, "crates/core/Cargo.toml",
             lambda t: t.replace("[lints]\nworkspace = true\n", '[lints.clippy]\nneedless_return = "allow"\n'))
        rc, out = self.run_check(r)
        self.assertEqual(rc, 1, out)
        self.assertIn("error: P04", out)

        edit(r, "docs/rust-policy/exceptions.toml",
             lambda t: t + exc("EXC-0001", "lint-config", "M02", "crates/core", "clippy::needless_return"))
        rc, out = self.run_check(r)
        self.assertEqual(rc, 0, out)

        # Decoupled [profile.test] / [profile.dev] check runs when "test" is adopted without "clippy"
        r2 = minimal_consumer()
        edit(r2, "rust-policy.toml", lambda t: t.replace('checks = ["fmt", "clippy", "deny"]', 'checks = ["fmt", "test"]'))
        edit(r2, "Cargo.toml", lambda t: t + "\n[profile.test]\noverflow-checks = false\n")
        rc, out = self.run_check(r2)
        self.assertEqual(rc, 1, out)
        self.assertIn("error: P04", out)
        self.assertIn("M27", out)

    def test_p17_autobins_dylib_and_patch_replace(self):
        # autobins = false hiding tracked src/main.rs
        def hide_main(r):
            edit(r, "crates/app/src/lib.rs", lambda t: "#![forbid(unsafe_code)]\npub fn f() {}\n")
            edit(r, "crates/app/Cargo.toml", lambda t: t.replace("[package]\n", "[package]\nautobins = false\n"))
        out = self.assertFinding(hide_main, "P17")
        self.assertIn("crates/app/src/main.rs", out)

        # dylib with doctest = false
        out = self.assertFinding(
            lambda r: edit(r, "crates/core/Cargo.toml", lambda t: t + '\n[lib]\ncrate-type = ["dylib"]\ndoctest = false\n'),
            "P17",
        )
        self.assertIn("doctest = false", out)

        # [patch.crates-io]
        def add_patch(r):
            edit(r, "vendor/itoa/Cargo.toml", lambda t: '[package]\nname = "itoa"\nversion = "1.0.18"\nedition = "2021"\n')
            edit(r, "vendor/itoa/src/lib.rs", lambda t: "")
            edit(r, "Cargo.toml", lambda t: t + '\n[patch.crates-io]\nitoa = { path = "vendor/itoa" }\n')
        out = self.assertFinding(add_patch, "P17")
        self.assertIn("patch:crates-io:itoa", out)

        r = consumer()
        add_patch(r)
        edit(r, "docs/rust-policy/exceptions.toml",
             lambda t: t + exc("EXC-0001", "manifest", "P17", "patch:crates-io:itoa"))
        # R-04: local [patch] path outside workspace also requires explicit nested:<dir> exception
        rc_only_patch, out_only_patch = self.run_check(r)
        self.assertEqual(rc_only_patch, 1, out_only_patch)
        self.assertIn("nested:vendor/itoa", out_only_patch)
        edit(r, "docs/rust-policy/exceptions.toml",
             lambda t: t + exc("EXC-0002", "manifest", "P17", "nested:vendor/itoa"))
        rc, out = self.run_check(r)
        self.assertEqual(rc, 0, out)

        # [replace]
        out = self.assertFinding(lambda r: edit(r, "Cargo.toml", lambda t: t + '\n[replace]\n'), "P17")
        self.assertIn("replace", out)
        r2 = consumer()
        edit(r2, "Cargo.toml", lambda t: t + '\n[replace]\n')
        edit(r2, "docs/rust-policy/exceptions.toml",
             lambda t: t + exc("EXC-0001", "manifest", "P17", "replace"))
        rc, out = self.run_check(r2)
        self.assertEqual(rc, 0, out)

    def test_ratchet_hardening_bool_toml_and_missing_build_finished(self):
        # TOML bool as count, non-list ratchet, and invalid TOML must fail cleanly with P00 and no Traceback
        bool_ratchet = (
            '[[ratchet]]\nlint = "missing_docs"\npackage = "sample-core"\n'
            'exception = "EXC-0001"\n[ratchet.files]\n"crates/core/src/lib.rs" = true\n'
        )
        for bad in (bool_ratchet, "[[ratchet]\n", "ratchet = 1\n", "ratchet = [1]\n"):
            with self.subTest(bad=bad):
                r = consumer()
                edit(r, "docs/rust-policy/ratchet.toml", lambda t: bad)
                rc, out = self.run_check(r)
                self.assertEqual(rc, 1, out)
                self.assertIn("error: P00", out)
                self.assertNotIn("Traceback", out)

        # Empty or truncated clippy.json (missing build-finished success: true) preserves ratchet.toml
        warning_only = json.dumps({
            "reason": "compiler-message",
            "manifest_path": "/tmp/Cargo.toml",
            "message": {"level": "warning", "code": {"code": "missing_docs"}, "spans": []},
        }) + "\n"
        for clippy_out in ("", warning_only):
            for mode in ("--update", "--init"):
                with self.subTest(clippy_out=bool(clippy_out), mode=mode):
                    r = self.ratchet_fixture()
                    edit(r, "clippy.json", lambda t: clippy_out)
                    baseline = (r / "docs/rust-policy/ratchet.toml").read_text()
                    result = policy(r, "ratchet", "clippy.json", mode)
                    self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                    self.assertEqual((r / "docs/rust-policy/ratchet.toml").read_text(), baseline)

    def test_m01_cargo_config_source_and_target_rustflags(self):
        self.assertFinding(
            lambda r: edit(r, ".cargo/config.toml", lambda t: '[source.crates-io]\nreplace-with = "vendored"\n'),
            "P05",
        )
        def target_rustflags(r):
            edit(r, ".cargo/config.toml", lambda t: '[target.x86_64-unknown-linux-gnu]\nrustflags = ["-Cdebuginfo=0"]\n')
            edit(r, "docs/rust-policy/exceptions.toml",
                 lambda t: t + exc("EXC-0001", "cargo-config", "P05", "target.x86_64-unknown-linux-gnu.rustflags"))
        self.assertFinding(target_rustflags, "P05")

    def test_m02_workflow_empty_branches(self):
        self.assertFinding(
            lambda r: edit(r, ".github/workflows/rust-policy.yml",
                           lambda t: t.replace('branches: ["main"]', "branches: []")),
            "P15",
            ci=True,
        )

    def test_m04_malformed_toml_and_nontable_sections(self):
        malformed_files = [
            ("Cargo.toml", "P03"),
            ("rust-policy.toml", "P00"),
            (".rust-policy/lock.toml", "P01"),
            ("deny.toml", "P11"),
            ("rust-toolchain.toml", "P06"),
            ("rustfmt.toml", "P06"),
            (".cargo/config.toml", "P05"),
            ("docs/rust-policy/exceptions.toml", "P10"),
        ]
        for relpath, code in malformed_files:
            with self.subTest(relpath=relpath):
                out = self.assertFinding(lambda r, p=relpath: edit(r, p, lambda t: "invalid = [\n"), code)
                self.assertNotIn("Traceback", out)

        base_profile = (
            'schema = 1\n'
            '[policy]\nowners = ["@mbras/rust-policy-owners"]\n'
            '[adoption]\nci = "reusable"\nagents = "block"\nchecks = ["fmt", "clippy", "test", "doc", "msrv", "deny", "miri"]\n'
            '[toolchain]\nstable = "1.97.0"\nmsrv = "1.85"\nedition = "2024"\nnightly = "nightly-2026-10-15"\n'
            '[crates]\nlibraries = ["crates/core", "crates/ffi"]\nunsafe_allowed = ["crates/ffi"]\n'
            '[build]\nrustflags = []\n'
            '[[feature_sets]]\nid = "default"\nargs = ""\n'
        )
        for section in ("policy", "adoption", "toolchain", "crates", "build"):
            with self.subTest(section=section):
                r = consumer()
                body = re.sub(rf"(?ms)^\[{section}\].*?(?=^\[|\Z)", "", base_profile.removeprefix("schema = 1\n"))
                bad_profile = f"schema = 1\n{section} = 1\n" + body
                edit(r, "rust-policy.toml", lambda t, b=bad_profile: b)
                rc, out = self.run_check(r, "--base", "HEAD^1")
                self.assertEqual(rc, 1, out)
                self.assertIn("error: P00", out)
                self.assertNotIn("Traceback", out)

    def test_m05_untracked_override_and_opencode_json(self):
        r = consumer()
        commit(r)
        edit(r, "crates/core/AGENTS.override.md", lambda t: "local override\n")
        rc, out = self.run_check(r, do_commit=False)
        self.assertEqual(rc, 0, out)
        self.assertIn("warning: P12", out)
        self.assertIn("crates/core/AGENTS.override.md", out)

        self.assertFinding(lambda r: edit(r, "opencode.json", lambda t: "{invalid json\n"), "P12")
        self.assertFinding(lambda r: edit(r, "opencode.json", lambda t: '{"instructions": ["AGENTS.md"]}\n'), "P12")

    def test_m06_register_kind_rule_and_lint_constraints(self):
        self.assertFinding(
            lambda r: edit(r, "docs/rust-policy/exceptions.toml",
                           lambda t: t + exc("EXC-0001", "lint", "P05", "alias", "dead_code")),
            "P10",
        )
        self.assertFinding(
            lambda r: edit(r, "docs/rust-policy/exceptions.toml",
                           lambda t: t + exc("EXC-0001", "guide", "M10", "crates/core", "dead_code")),
            "P10",
        )
        out = self.assertFinding(
            lambda r: edit(r, "docs/rust-policy/exceptions.toml",
                           lambda t: t + exc("EXC-0002", "lint", "M02", "crates/core", "clippy::too_many_arguments",
                                             created=f"{TODAY}T00:00:00", expires=TODAY + datetime.timedelta(days=30))),
            "P10",
        )
        self.assertNotIn("Traceback", out)
        self.assertFinding(
            lambda r: edit(r, "docs/rust-policy/exceptions.toml",
                           lambda t: t + exc("EXC-0003", "lint", "M02", "crates/core", lint=None).replace(
                               'rule = "M02"', 'rule = "M02"\nlint = "   "')),
            "P10",
        )
        def dup_exc(r):
            first = exc("EXC-0001", "lint", "M02", "crates/other", "clippy::too_many_arguments")
            second = exc("EXC-0001", "lint", "M02", "crates/core", "clippy::too_many_arguments")
            edit(r, "docs/rust-policy/exceptions.toml", lambda t: t + first + second)
            edit(r, "crates/core/src/lib.rs",
                 lambda t: '#![allow(clippy::too_many_arguments, reason = "EXC-0001: legacy")]\n' + t)
        dup_out = self.assertFinding(dup_exc, "P10")
        self.assertIn("defined twice", dup_out)
        self.assertIn("error: P09 ", dup_out)

    def test_b02_spaced_and_commented_inner_attributes(self):
        for snippet in (
            '# ![allow(clippy::all, reason = "bypass")]\n',
            '#/**/![allow(clippy::all, reason = "bypass")]\n',
            '# ![rustfmt::skip]\n',
            '# ![cfg_attr(rustfmt, rustfmt::skip)]\n',
        ):
            with self.subTest(snippet=snippet.strip()):
                self.assertFinding(
                    lambda r, s=snippet: edit(r, "crates/core/src/lib.rs", lambda t: s + t),
                    "P09",
                )
        code, bare = POLICY.lex('# ![forbid(unsafe_code)]\npub fn ok() {}\n')
        self.assertTrue(POLICY.has_crate_lint(code, bare, {"forbid"}, "unsafe_code"))

    def test_b03_ignore_checked_when_test_adopted_without_clippy(self):
        def bare_ignore(r):
            edit(r, "rust-policy.toml", lambda t: re.sub(r"^checks = .*", 'checks = ["test"]', t, flags=re.M))
            edit(r, "crates/core/src/lib.rs", lambda t: t.replace("    #[test]\n", "    #[test]\n    #[ignore]\n"))
        self.assertFinding(bare_ignore, "P09")

        r_ok = consumer()
        edit(r_ok, "rust-policy.toml", lambda t: re.sub(r"^checks = .*", 'checks = ["test"]', t, flags=re.M))
        edit(r_ok, "crates/core/src/lib.rs",
             lambda t: t.replace("    #[test]\n", '    #[test]\n    #[ignore = "needs ffmpeg"]\n'))
        rc_ok, out_ok = self.run_check(r_ok)
        self.assertEqual(rc_ok, 0, out_ok)

    def test_b04_multiline_feature_args_are_normalized(self):
        repo = consumer()
        edit(repo, "rust-policy.toml", lambda t: t.split("[[feature_sets]]", 1)[0] +
             '[[feature_sets]]\nid = "combo"\nargs = """--no-default-features\n  --features=probe"""\n')
        commit(repo)
        res = policy(repo, "plan")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        plan = dict(l.split("=", 1) for l in res.stdout.splitlines())
        matrix = json.loads(plan["matrix"])
        self.assertEqual(matrix, [{"id": "combo", "args": "--no-default-features --features=probe", "os": "ubuntu-24.04"}])
        feat = policy(repo, "get", "feature_args")
        self.assertEqual(feat.returncode, 0, feat.stderr)
        self.assertEqual(feat.stdout.strip().splitlines(), ["--no-default-features --features=probe"])

    def test_b05_manifest_graph_checked_without_test_adoption(self):
        for name, mutate in (
            ("patch", lambda t: t + '\n[patch.crates-io]\nitoa = { path = "crates/core" }\n'),
            ("replace", lambda t: t + '\n[replace]\n"itoa:1.0.18" = { path = "crates/core" }\n'),
            ("exclude", lambda t: t.replace('members = ["crates/*"]', 'members = ["crates/*"]\nexclude = ["extra"]')),
        ):
            with self.subTest(name=name):
                def apply_edit(r, fn=mutate):
                    edit(r, "rust-policy.toml", lambda t: re.sub(r"^checks = .*", 'checks = ["fmt", "clippy", "deny"]', t, flags=re.M))
                    edit(r, "Cargo.toml", fn)
                self.assertFinding(apply_edit, "P17")

    def test_b06_zeroed_ratchet_cannot_be_removed_without_enabling_lint(self):
        repo = consumer()
        edit(repo, "docs/rust-policy/exceptions.toml",
             lambda t: t + exc("EXC-0001", "lint", "M09", "crates/core", "clippy::unwrap_used"))
        edit(repo, "docs/rust-policy/ratchet.toml",
             lambda _: '[[ratchet]]\nlint = "clippy::unwrap_used"\npackage = "sample-core"\nexception = "EXC-0001"\n[ratchet.files]\n"crates/core/src/lib.rs" = 0\n')
        commit(repo)
        (repo / "docs/rust-policy/ratchet.toml").unlink()
        rc, out = self.run_check(repo, "--base", "HEAD^1")
        self.assertEqual(rc, 1, out)
        self.assertIn("error: P18 ", out)
        self.assertIn("removed at 0 without enabling clippy::unwrap_used", out)

        edit(repo, "Cargo.toml", lambda t: t + '\nunwrap_used = "deny"\n')
        rc2, out2 = self.run_check(repo, "--base", "HEAD~2")
        self.assertEqual(rc2, 0, out2)

    def test_b07_feature_sets_cannot_shrink_and_required_features_must_be_covered(self):
        repo = consumer()
        edit(repo, "rust-policy.toml", lambda t: t.split("[[feature_sets]]", 1)[0] +
             '[[feature_sets]]\nid = "default"\nargs = ""\n')
        rc, out = self.run_check(repo, "--base", "HEAD^1")
        self.assertEqual(rc, 1, out)
        self.assertIn("error: P02 ", out)
        self.assertIn("feature_sets cannot drop", out)

        repo2 = consumer()
        edit(repo2, "rust-policy.toml", lambda t: t.split("[[feature_sets]]", 1)[0] +
             '[[feature_sets]]\nid = "default"\nargs = ""\n')
        edit(repo2, "crates/core/Cargo.toml", lambda t: t +
             '\n[features]\nnever_on = []\n\n[[test]]\nname = "gated"\nrequired-features = ["never_on"]\n')
        edit(repo2, "crates/core/tests/gated.rs", lambda _: "#[test]\nfn gated() {}\n")
        rc2, out2 = self.run_check(repo2)
        self.assertEqual(rc2, 1, out2)
        self.assertIn("error: P17 ", out2)
        self.assertIn("required-features", out2)

        edit(repo2, "rust-policy.toml", lambda t: t + '\n[[feature_sets]]\nid = "gated"\nargs = "--features=never_on"\n')
        rc3, out3 = self.run_check(repo2)
        self.assertEqual(rc3, 0, out3)

    def test_o02_rustfmt_disable_all_formatting_rejected(self):
        self.assertFinding(
            lambda r: edit(r, "rustfmt.toml", lambda t: t + "\ndisable_all_formatting = true\n"),
            "P06",
        )

    def test_p15_structural_yaml_triggers_avoid_false_positives(self):
        r_ok = consumer()
        edit(r_ok, ".github/workflows/ci-extra.yml", lambda _: (
            "name: extra\n"
            "on: [push, pull_request]\n"
            "jobs:\n"
            "  check:\n"
            "    runs-on: ubuntu-24.04\n"
            "    steps:\n"
            "      - name: guard against workflow_run and pull_request_target\n"
            "        run: echo pull_request_target workflow_run\n"
        ))
        rc, out = self.run_check(r_ok)
        self.assertEqual(rc, 0, out)

        self.assertFinding(
            lambda r: edit(r, ".github/workflows/bad1.yml", lambda _: "on: [push, pull_request_target]\njobs: {}\n"),
            "P15",
        )
        self.assertFinding(
            lambda r: edit(r, ".github/workflows/bad2.yml", lambda _: "on:\n  workflow_run:\n    workflows: [ci]\njobs: {}\n"),
            "P15",
        )

    def test_p16_unsafe_owners_and_critical_crates(self):
        def add_unsafe_owners(r):
            edit(r, "rust-policy.toml", lambda t: t
                 .replace('owners = ["@mbras/rust-policy-owners"]',
                          'owners = ["@mbras/rust-policy-owners"]\nunsafe_owners = ["@mbras/rust-safety"]')
                 .replace('unsafe_allowed = ["crates/ffi"]',
                          'unsafe_allowed = ["crates/ffi"]\ncritical = ["crates/core"]'))
        self.assertFinding(add_unsafe_owners, "P16")

        r_ok = consumer()
        add_unsafe_owners(r_ok)
        edit(r_ok, ".github/CODEOWNERS",
             lambda t: "* @mbras/engineers\n/crates/ffi/ @mbras/rust-safety\n/crates/core/ @mbras/rust-safety\n\n" + t)
        rc, out = self.run_check(r_ok)
        self.assertEqual(rc, 0, out)

    def test_p16_warns_when_reusable_codeowners_lacks_catchall(self):
        r = consumer()
        rc, out = self.run_check(r)
        self.assertEqual(rc, 0, out)
        self.assertIn("warning: P16", out)
        edit(r, ".github/CODEOWNERS", lambda t: "* @mbras/engineers\n\n" + t)
        rc2, out2 = self.run_check(r)
        self.assertEqual(rc2, 0, out2)
        self.assertNotIn("warning: P16", out2)

    def test_p17_nested_cargo_toml_rejected_unless_exempted(self):
        def add_nested(r):
            edit(r, "tools/svc/Cargo.toml", lambda _: '[workspace]\n[package]\nname = "svc"\nversion = "0.1.0"\nedition = "2024"\n')
            edit(r, "tools/svc/src/lib.rs", lambda _: "pub fn hidden() {}\n")
        self.assertFinding(add_nested, "P17")

        r_ok = consumer()
        add_nested(r_ok)
        edit(r_ok, "docs/rust-policy/exceptions.toml", lambda t: t + exc("EXC-0001", "manifest", "P17", "nested:tools/svc"))
        rc, out = self.run_check(r_ok)
        self.assertEqual(rc, 0, out)

    def test_p19_non_miri_ignore_growth_rejected_unless_exempted(self):
        r = consumer()
        edit(r, "crates/core/src/lib.rs", lambda t: t.replace("    #[test]\n", '    #[test]\n    #[ignore = "flaky"]\n'))
        rc, out = self.run_check(r, "--base", "HEAD^1")
        self.assertEqual(rc, 1, out)
        self.assertIn("error: P19 ", out)

        r_miri = consumer()
        edit(r_miri, "crates/core/src/lib.rs",
             lambda t: t.replace("    #[test]\n", '    #[test]\n    #[cfg_attr(miri, ignore = "needs OS")]\n'))
        rc_m, out_m = self.run_check(r_miri, "--base", "HEAD^1")
        self.assertEqual(rc_m, 0, out_m)

        r_exc = consumer()
        edit(r_exc, "docs/rust-policy/exceptions.toml", lambda t: t + exc("EXC-0001", "guide", "P19", "crates/core"))
        edit(r_exc, "crates/core/src/lib.rs",
             lambda t: t.replace("    #[test]\n", '    #[test]\n    #[ignore = "EXC-0001: needs ffmpeg"]\n'))
        rc_e, out_e = self.run_check(r_exc, "--base", "HEAD^1")
        self.assertEqual(rc_e, 0, out_e)

    def test_adoption_visibility_public_enforces_pr_template_and_warns_catchall(self):
        r = consumer()
        edit(r, "rust-policy.toml", lambda t: t.replace('agents = "block"\n', 'agents = "block"\nvisibility = "public"\n'))
        rc, out = self.run_check(r)
        self.assertEqual(rc, 0, out)
        self.assertIn("warning: P16", out)

        edit(r, ".github/pull_request_template.md", lambda _: "# Plain PR template\n")
        rc2, out2 = self.run_check(r)
        self.assertEqual(rc2, 1, out2)
        self.assertIn("error: P12", out2)
        self.assertIn("Human-owned", out2)

    def test_non_cfg_test_mod_cannot_spoof_test_file_exemption(self):
        r = consumer()
        edit(r, "crates/core/src/shared.rs", lambda _: '#[allow(clippy::all, reason = "spoof")]\npub fn x() {}\n')
        edit(r, "crates/core/src/lib.rs", lambda t: t + "\nmod shared;\n#[cfg(test)]\nmod shared_unused;\n")
        # Both unconditional `mod shared;` and `#[cfg(test)] mod shared;` must keep shared.rs as production code
        edit(r, "crates/core/src/lib.rs", lambda t: t.replace("mod shared_unused;", "mod shared;"))
        rc, out = self.run_check(r)
        self.assertEqual(rc, 1, out)
        self.assertIn("error: P09", out)
        self.assertIn("crates/core/src/shared.rs", out)

    def test_v130_council_hardening_p15_p19_p02_p11_p16_p17(self):
        # F-03 / N-01: P15 catches unindented sequence, multiline flow list, and anchor under on:
        for name, wf in (
            ("unindented-seq", "name: x\non:\n- pull_request_target\njobs: {}\n"),
            ("multiline-flow", "name: x\non: [push,\n  pull_request_target]\njobs: {}\n"),
            ("anchor-block", "name: x\non: &t\n  workflow_run:\n    workflows: [ci]\njobs: {}\n"),
        ):
            with self.subTest(p15=name):
                r = consumer()
                edit(r, ".github/workflows/evil.yml", lambda _, body=wf: body)
                rc, out = self.run_check(r)
                self.assertEqual(rc, 1, out)
                self.assertIn("error: P15", out)

        # F-04 / N-02: P19 symmetric base/head counting + exact EXC binding + all(miri, unix) + rename
        r_p19 = consumer()
        edit(r_p19, "docs/rust-policy/exceptions.toml", lambda t: t + exc("EXC-0001", "guide", "P19", "crates/core"))
        edit(r_p19, "crates/core/src/lib.rs",
             lambda t: t + '\n#[test]\n#[ignore = "EXC-0001: hw"]\nfn hw_a() {}\n')
        commit(r_p19)
        # Adding an unapproved ignore alongside an existing exempted ignore MUST fail P19 (not 1<=1)
        edit(r_p19, "crates/core/src/lib.rs",
             lambda t: t + '#[test]\n#[ignore = "flaky"]\nfn flaky_b() {}\n')
        rc, out = self.run_check(r_p19, "--base", "HEAD^1")
        self.assertEqual(rc, 1, out)
        self.assertIn("error: P19", out)
        # cfg_attr(all(miri, unix), ignore = "...") counts as Miri-only
        edit(r_p19, "crates/core/src/lib.rs",
             lambda t: t.replace('#[ignore = "flaky"]', '#[cfg_attr(all(miri, unix), ignore = "os")]'))
        rc_ok, out_ok = self.run_check(r_p19, "--base", "HEAD~2")
        self.assertEqual(rc_ok, 0, out_ok)

        # F-01 / N-06: P02 blocks removing or lowering an existing workspace lint without exception
        r_lint = consumer()
        edit(r_lint, "Cargo.toml", lambda t: t + '\nunwrap_used = "deny"\n')
        commit(r_lint)
        edit(r_lint, "Cargo.toml", lambda t: t.replace('unwrap_used = "deny"\n', ""))
        rc_l, out_l = self.run_check(r_lint, "--base", "HEAD^1")
        self.assertEqual(rc_l, 1, out_l)
        self.assertIn("error: P02", out_l)
        self.assertIn("clippy::unwrap_used", out_l)

        # F-02: undeclared required-features rejected even when --all-features is configured
        r_req = consumer()
        edit(r_req, "crates/core/Cargo.toml",
             lambda t: t + '\n[[test]]\nname = "ghost"\nrequired-features = ["does_not_exist"]\n')
        edit(r_req, "crates/core/tests/ghost.rs", lambda _: "#[test]\nfn ghost() {}\n")
        rc_req, out_req = self.run_check(r_req)
        self.assertEqual(rc_req, 1, out_req)
        self.assertIn("error: P17", out_req)

        # F-05 / F-06 / O-02 / --cfg=miri: reject ./crates/core, ownerless trailing *, db-urls, --cfg=miri
        self.assertFinding(
            lambda r: edit(r, "rust-policy.toml", lambda t: t.replace("[crates]\n", '[crates]\ncritical = ["./crates/core"]\n')),
            "P00",
        )
        self.assertFinding(
            lambda r: edit(r, "rust-policy.toml", lambda t: t + '\n[build]\nrustflags = ["--cfg=miri"]\n'),
            "P00",
        )
        self.assertFinding(
            lambda r: edit(r, "deny.toml", lambda t: t.replace("[advisories]\n", '[advisories]\ndb-urls = []\n')),
            "P11",
        )
        r_star = consumer()
        edit(r_star, ".github/CODEOWNERS", lambda t: "* @mbras/engineers\n*\n" + t)
        rc_s, out_s = self.run_check(r_star)
        self.assertEqual(rc_s, 0, out_s)
        self.assertIn("warning: P16", out_s)

    def test_v131_fable_residuals_r01_to_r04(self):
        # R-01: escaped double-quoted trigger scalar and YAML alias into jobs: fail closed in P15
        for name, wf in (
            ("escaped-scalar", 'name: x\non: ["pull_request_t\\u0061rget"]\njobs: {}\n'),
            ("alias-into-jobs", "name: x\non: *t\njobs:\n  b:\n    env: {X: &t pull_request_target}\n    runs-on: ubuntu-24.04\n    steps: []\n"),
        ):
            with self.subTest(r01=name):
                r = consumer()
                edit(r, ".github/workflows/evil.yml", lambda _, body=wf: body)
                rc, out = self.run_check(r)
                self.assertEqual(rc, 1, out)
                self.assertIn("error: P15", out)

        # R-02: member-level [lints] lowering/removal rejected by P02 compared to --base
        r_mem = minimal_consumer()
        edit(r_mem, "crates/core/Cargo.toml",
             lambda t: t.replace("[lints]\nworkspace = true\n", '[lints.clippy]\nunwrap_used = "deny"\n'))
        commit(r_mem)
        edit(r_mem, "crates/core/Cargo.toml",
             lambda t: t.replace('unwrap_used = "deny"\n', ""))
        rc_m, out_m = self.run_check(r_mem, "--base", "HEAD^1")
        self.assertEqual(rc_m, 1, out_m)
        self.assertIn("error: P02", out_m)
        self.assertIn("clippy::unwrap_used", out_m)

        # R-03: HTML comment mentioning Human-owned does not satisfy public PR template check
        r_pub = consumer()
        edit(r_pub, "rust-policy.toml", lambda t: t.replace('agents = "block"\n', 'agents = "block"\nvisibility = "public"\n'))
        edit(r_pub, ".github/pull_request_template.md",
             lambda _: "<!-- Human-owned Responsible engineer M34 -->\n## Summary\n")
        rc_p, out_p = self.run_check(r_pub)
        self.assertEqual(rc_p, 1, out_p)
        self.assertIn("error: P12", out_p)

    def test_v140_pure_crates_fuzz_nextest_clippy_snapshots_and_issue_comment(self):
        def assert_clean(mutate):
            r = consumer()
            mutate(r)
            rc, out = self.run_check(r)
            self.assertEqual(rc, 0, out)

        # 1. crates.pure passes for clean pure crate, fails when depending on impure runtime crate, allows dev-deps
        r_pure = consumer()
        edit(r_pure, "rust-policy.toml", lambda t: t.replace("[crates]\n", '[crates]\npure = ["crates/core"]\n'))
        rc, out = self.run_check(r_pure)
        self.assertEqual(rc, 0, out)
        # Create a local stub workspace member named "tokio" and transitive "mid" to simulate impure deps without network
        edit(r_pure, "crates/tokio/Cargo.toml", lambda _: '[package]\nname = "tokio"\nversion = "0.1.0"\nedition = "2024"\nrust-version = "1.85"\n\n[lints]\nworkspace = true\n')
        edit(r_pure, "crates/tokio/src/lib.rs", lambda _: "#![forbid(unsafe_code)]\n")
        edit(r_pure, "crates/mid/Cargo.toml", lambda _: '[package]\nname = "mid"\nversion = "0.1.0"\nedition = "2024"\nrust-version = "1.85"\n\n[lints]\nworkspace = true\n\n[dependencies]\ntokio = { path = "../tokio" }\n')
        edit(r_pure, "crates/mid/src/lib.rs", lambda _: "#![forbid(unsafe_code)]\n")
        edit(r_pure, "Cargo.toml", lambda t: t.replace('"crates/app"]', '"crates/app", "crates/tokio", "crates/mid"]'))
        # dev-dependency on tokio is allowed in pure crate
        edit(r_pure, "crates/core/Cargo.toml", lambda t: t + '\n[dev-dependencies]\ntokio = { path = "../tokio" }\n')
        sh("cargo", "generate-lockfile", "--offline", cwd=r_pure)
        rc_dev, out_dev = self.run_check(r_pure)
        self.assertEqual(rc_dev, 0, out_dev)
        # optional normal dependency on tokio must also fail P07
        edit(
            r_pure,
            "crates/core/Cargo.toml",
            lambda t: t.replace(
                '[dev-dependencies]\ntokio = { path = "../tokio" }',
                '[dependencies]\ntokio = { path = "../tokio", optional = true }',
            ),
        )
        sh("cargo", "generate-lockfile", "--offline", cwd=r_pure)
        rc_opt, out_opt = self.run_check(r_pure)
        self.assertEqual(rc_opt, 1, out_opt)
        self.assertIn("error: P07", out_opt)
        self.assertIn("tokio", out_opt)
        # transitive 2-hop dependency (core -> mid -> tokio) fails P07
        edit(
            r_pure,
            "crates/core/Cargo.toml",
            lambda t: t.replace('tokio = { path = "../tokio", optional = true }', 'mid = { path = "../mid" }'),
        )
        sh("cargo", "generate-lockfile", "--offline", cwd=r_pure)
        rc_trans, out_trans = self.run_check(r_pure)
        self.assertEqual(rc_trans, 1, out_trans)
        self.assertIn("error: P07", out_trans)
        self.assertIn("mid -> tokio", out_trans)

        # 2. [fuzz] dirs exempts standalone fuzz manifest ONLY when "fuzz" is adopted and exact dir matches
        r_fuzz = consumer()
        edit(r_fuzz, "fuzz/Cargo.toml", lambda _: '[package]\nname = "fuzz-pkg"\nversion = "0.0.0"\nedition = "2024"\n\n[[bin]]\nname = "fuzz_it"\npath = "fuzz_targets/fuzz_it.rs"\n')
        edit(r_fuzz, "fuzz/fuzz_targets/fuzz_it.rs", lambda _: "fn main() {}\n")
        edit(r_fuzz, "fuzz/Cargo.lock", lambda _: "version = 4\n")
        rc_f1, out_f1 = self.run_check(r_fuzz)
        self.assertEqual(rc_f1, 1, out_f1)
        self.assertIn("error: P17", out_f1)
        # Declaring [fuzz] dirs WITHOUT adopting "fuzz" must NOT exempt P17 (closes C-02 bypass)
        edit(r_fuzz, "rust-policy.toml", lambda t: t + '\n[fuzz]\ndirs = ["fuzz"]\n')
        rc_f_unadopted, out_f_unadopted = self.run_check(r_fuzz)
        self.assertEqual(rc_f_unadopted, 1, out_f_unadopted)
        self.assertIn("error: P17", out_f_unadopted)
        # Adopting "fuzz" requires CODEOWNERS on /fuzz/ (P16)
        edit(r_fuzz, "rust-policy.toml", lambda t: t.replace('"miri"]', '"miri", "fuzz"]'))
        rc_f_noowner, out_f_noowner = self.run_check(r_fuzz)
        self.assertEqual(rc_f_noowner, 1, out_f_noowner)
        self.assertIn("error: P16", out_f_noowner)
        edit(r_fuzz, ".github/CODEOWNERS", lambda t: t + "/fuzz/ @mbras/rust-policy-owners\n")
        rc_f2, out_f2 = self.run_check(r_fuzz)
        self.assertEqual(rc_f2, 0, out_f2)
        # Nested Cargo.toml inside fuzz/sub/ must still fail P17
        edit(r_fuzz, "fuzz/sub/Cargo.toml", lambda _: '[package]\nname = "hidden"\nversion = "0.0.0"\nedition = "2024"\n')
        rc_f_sub, out_f_sub = self.run_check(r_fuzz)
        self.assertEqual(rc_f_sub, 1, out_f_sub)
        self.assertIn("error: P17", out_f_sub)

        # 3. .config/nextest.toml protected by CODEOWNERS (P16) and checked by P05
        r_nx = consumer()
        edit(r_nx, ".github/CODEOWNERS", lambda t: t.replace("nextest.toml           @mbras/rust-policy-owners\n", ""))
        rc_nx0, out_nx0 = self.run_check(r_nx)
        self.assertEqual(rc_nx0, 1, out_nx0)
        self.assertIn("error: P16", out_nx0)

        self.assertFinding(
            lambda r: edit(r, ".config/nextest.toml", lambda _: '[profile.default]\ndefault-filter = "not test(slow)"\n'),
            "P05",
        )
        self.assertFinding(
            lambda r: edit(r, ".config/nextest.toml", lambda _: '[profile.ci]\nretries = 2\n'),
            "P05",
        )
        assert_clean(
            lambda r: (
                edit(r, ".config/nextest.toml", lambda _: '[profile.ci]\nretries = 2\n'),
                edit(r, "docs/rust-policy/exceptions.toml", lambda t: t + exc("EXC-0001", "cargo-config", "P05", "nextest.profile.ci.retries")),
            )
        )

        # 4. [test] runner validation
        r_tr = consumer()
        edit(r_tr, "rust-policy.toml", lambda t: t + '\n[test]\nrunner = "nextest"\n')
        commit(r_tr)
        g = policy(r_tr, "get", "test_runner")
        self.assertEqual(g.returncode, 0, g.stderr)
        self.assertEqual(g.stdout.strip(), "nextest")
        self.assertFinding(
            lambda r: edit(r, "rust-policy.toml", lambda t: t + '\n[test]\nrunner = "bogus"\n'),
            "P00",
        )

        # 5. clippy.toml validation (reason required on disallowed-*, divergent msrv fails, matching msrv warns)
        self.assertFinding(
            lambda r: edit(r, "clippy.toml", lambda _: 'disallowed-methods = ["std::env::var"]\n'),
            "P06",
        )
        self.assertFinding(
            lambda r: edit(r, "clippy.toml", lambda _: 'msrv = "1.80"\n'),
            "P06",
        )
        r_msrv_warn = consumer()
        edit(r_msrv_warn, "clippy.toml", lambda _: 'msrv = "1.85"\n')
        rc_mw, out_mw = self.run_check(r_msrv_warn)
        self.assertEqual(rc_mw, 0, out_mw)
        self.assertIn("warning: P06", out_mw)
        assert_clean(
            lambda r: edit(r, "clippy.toml", lambda _: 'disallowed-methods = [{ path = "std::env::var", reason = "use typed config" }]\n'),
        )

        # 6. Pending snapshots rejected by P17
        self.assertFinding(
            lambda r: edit(r, "crates/core/tests/snapshots/a.snap.new", lambda _: "pending\n"),
            "P17",
        )
        self.assertFinding(
            lambda r: edit(r, "crates/core/tests/b.pending-snap", lambda _: "pending\n"),
            "P17",
        )

        # 7. P15 blocks issue_comment without workflow exception
        self.assertFinding(
            lambda r: edit(r, ".github/workflows/bot.yml", lambda _: "name: bot\non: issue_comment\njobs: {}\n"),
            "P15",
        )
        assert_clean(
            lambda r: (
                edit(r, ".github/workflows/bot.yml", lambda _: "name: bot\non: issue_comment\njobs: {}\n"),
                edit(r, "docs/rust-policy/exceptions.toml", lambda t: t + exc("EXC-0001", "workflow", "P15", ".github/workflows/bot.yml")),
            )
        )

        # 8. workspace.dir rejects traversal or nonexistent directory
        self.assertFinding(
            lambda r: edit(r, "rust-policy.toml", lambda t: t + '\n[workspace]\ndir = "../escape"\n'),
            "P00",
        )
        self.assertFinding(
            lambda r: edit(r, "rust-policy.toml", lambda t: t + '\n[workspace]\ndir = "missing-subdir"\n'),
            "P00",
        )

    def test_v140_fuzz_autodiscovery_and_nextest_overrides(self):
        # 1. nextest [[profile.*.overrides]] retries and default-filter fail P05 unless exempted
        self.assertFinding(
            lambda r: edit(r, ".config/nextest.toml", lambda _: '[profile.ci]\nfail-fast = false\n[[profile.ci.overrides]]\nfilter = "all()"\nretries = 2\n'),
            "P05",
        )
        self.assertFinding(
            lambda r: edit(r, ".config/nextest.toml", lambda _: '[profile.ci]\n[[profile.ci.overrides]]\nfilter = "all()"\nretries = { backoff = "fixed", count = 1 }\n'),
            "P05",
        )
        self.assertFinding(
            lambda r: edit(r, ".config/nextest.toml", lambda _: '[profile.ci]\n[[profile.ci.overrides]]\ndefault-filter = "none()"\n'),
            "P05",
        )
        r_ov_ok = consumer()
        edit(r_ov_ok, ".config/nextest.toml", lambda _: '[profile.ci]\n[[profile.ci.overrides]]\nfilter = "test(flaky)"\nretries = 1\n')
        edit(r_ov_ok, "docs/rust-policy/exceptions.toml", lambda t: t + exc("EXC-0001", "cargo-config", "P05", "nextest.profile.ci.overrides.retries"))
        rc_ov, out_ov = self.run_check(r_ov_ok)
        self.assertEqual(rc_ov, 0, out_ov)

        # 2. nextest_ci_profile and nextest_nightly_profile detection
        r_nxp = consumer()
        edit(r_nxp, ".config/nextest.toml", lambda _: '[profile.ci]\nfail-fast = false\nretries = 0\n\n[profile.nightly]\nfail-fast = false\nretries = 0\n')
        commit(r_nxp)
        self.assertEqual(policy(r_nxp, "get", "nextest_ci_profile").stdout.strip(), "ci")
        self.assertEqual(policy(r_nxp, "get", "nextest_nightly_profile").stdout.strip(), "nightly")

        # 3. [fuzz] auto-discovers [[bin]] targets, enforces P14 fuzz/Cargo.lock, P16 CODEOWNERS, P02 monotonicity, sanitizer/nightly_seconds
        r_fz = consumer()
        edit(r_fz, "fuzz/Cargo.toml", lambda _: '[package]\nname = "fuzz-pkg"\nversion = "0.0.0"\nedition = "2024"\n\n[[bin]]\nname = "fuzz_codec"\npath = "fuzz_targets/fuzz_codec.rs"\n')
        edit(r_fz, "fuzz/fuzz_targets/fuzz_codec.rs", lambda _: "fn main() {}\n")
        edit(r_fz, ".github/CODEOWNERS", lambda t: t + "/fuzz/ @mbras/rust-policy-owners\n")
        edit(r_fz, "rust-policy.toml", lambda t: t.replace(
            '"miri"]', '"miri", "fuzz"]'
        ) + '\n[fuzz]\ndirs = ["fuzz"]\nnightly_seconds = 300\n')
        # Missing fuzz/Cargo.lock fails P14 when fuzz is adopted
        rc_nolock, out_nolock = self.run_check(r_fz)
        self.assertEqual(rc_nolock, 1, out_nolock)
        self.assertIn("error: P14", out_nolock)
        self.assertIn("fuzz/Cargo.lock", out_nolock)

        edit(r_fz, "fuzz/Cargo.lock", lambda _: "version = 4\n")
        rc_fz_ok, out_fz_ok = self.run_check(r_fz)
        self.assertEqual(rc_fz_ok, 0, out_fz_ok)
        self.assertEqual(policy(r_fz, "get", "run_fuzz").stdout.strip(), "true")
        self.assertEqual(policy(r_fz, "get", "fuzz_targets").stdout.strip(), "fuzz fuzz_codec")
        self.assertEqual(json.loads(policy(r_fz, "get", "fuzz_matrix").stdout), [{"dir": "fuzz", "target": "fuzz_codec"}])
        self.assertEqual(policy(r_fz, "get", "fuzz_nightly_seconds").stdout.strip(), "300")

        # Dropping a fuzz target compared to --base fails P02
        edit(r_fz, "fuzz/Cargo.toml", lambda _: '[package]\nname = "fuzz-pkg"\nversion = "0.0.0"\nedition = "2024"\n\n[[bin]]\nname = "fuzz_other"\npath = "fuzz_targets/fuzz_codec.rs"\n')
        rc_drop, out_drop = self.run_check(r_fz, "--base", "HEAD^1")
        self.assertEqual(rc_drop, 1, out_drop)
        self.assertIn("error: P02", out_drop)
        self.assertIn("fuzz:fuzz_codec", out_drop)

        # Dropping multiple fuzz targets requires an exception for EACH dropped target
        orig_exc = (r_fz / "docs/rust-policy/exceptions.toml").read_text()
        edit(r_fz, "fuzz/Cargo.toml", lambda _: (
            '[package]\nname = "fuzz-pkg"\nversion = "0.0.0"\nedition = "2024"\n\n'
            '[[bin]]\nname = "fuzz_a"\npath = "fuzz_targets/fuzz_codec.rs"\n\n'
            '[[bin]]\nname = "fuzz_b"\npath = "fuzz_targets/fuzz_codec.rs"\n\n'
            '[[bin]]\nname = "fuzz_keep"\npath = "fuzz_targets/fuzz_codec.rs"\n'
        ))
        commit(r_fz, "base with three fuzz targets")
        base_three = sh("git", "rev-parse", "HEAD", cwd=r_fz).stdout.strip()
        edit(r_fz, "fuzz/Cargo.toml", lambda _: (
            '[package]\nname = "fuzz-pkg"\nversion = "0.0.0"\nedition = "2024"\n\n'
            '[[bin]]\nname = "fuzz_keep"\npath = "fuzz_targets/fuzz_codec.rs"\n'
        ))
        edit(r_fz, "docs/rust-policy/exceptions.toml", lambda t: t + exc("EXC-0101", "manifest", "P17", "fuzz-drop:fuzz:fuzz_a"))
        rc_part, out_part = self.run_check(r_fz, "--base", base_three)
        self.assertEqual(rc_part, 1, out_part)
        self.assertIn("error: P02", out_part)
        self.assertIn("fuzz:fuzz_b", out_part)
        self.assertNotIn("fuzz:fuzz_a", out_part)

        edit(r_fz, "docs/rust-policy/exceptions.toml", lambda t: t + exc("EXC-0102", "manifest", "P17", "fuzz-drop:fuzz:fuzz_b"))
        rc_both, out_both = self.run_check(r_fz, "--base", base_three)
        self.assertEqual(rc_both, 0, out_both)

        # Restore single fuzz_codec state for subsequent sub-checks
        edit(r_fz, "docs/rust-policy/exceptions.toml", lambda _: orig_exc)
        edit(r_fz, "fuzz/Cargo.toml", lambda _: '[package]\nname = "fuzz-pkg"\nversion = "0.0.0"\nedition = "2024"\n\n[[bin]]\nname = "fuzz_codec"\npath = "fuzz_targets/fuzz_codec.rs"\n')

        # [patch] inside fuzz/Cargo.toml fails P17
        edit(r_fz, "fuzz/Cargo.toml", lambda t: t + '\n[patch.crates-io]\nitoa = { path = "../crates/core" }\n')
        rc_fpatch, out_fpatch = self.run_check(r_fz)
        self.assertEqual(rc_fpatch, 1, out_fpatch)
        self.assertIn("error: P17", out_fpatch)
        edit(r_fz, "fuzz/Cargo.toml", lambda t: t.split("\n[patch.crates-io]")[0] + "\n")

        # Leading-dash fuzz target name (--help) fails P00 (closes C-03 option injection)
        edit(r_fz, "fuzz/Cargo.toml", lambda t: t.replace('name = "fuzz_codec"', 'name = "--help"'))
        rc_dash, out_dash = self.run_check(r_fz)
        self.assertEqual(rc_dash, 1, out_dash)
        self.assertIn("error: P00", out_dash)
        edit(r_fz, "fuzz/Cargo.toml", lambda t: t.replace('name = "--help"', 'name = "fuzz_codec"'))

        # sanitizer = "none" rejected when crates.unsafe_allowed is non-empty
        edit(r_fz, "rust-policy.toml", lambda t: t + 'sanitizer = "none"\n')
        rc_san, out_san = self.run_check(r_fz)
        self.assertEqual(rc_san, 1, out_san)
        self.assertIn("error: P00", out_san)
        self.assertIn('sanitizer = "none"', out_san)

        # nightly_seconds out of bounds (both < 60 and > 2700) fails P00
        edit(r_fz, "rust-policy.toml", lambda t: t.replace('sanitizer = "none"\n', '').replace("nightly_seconds = 300", "nightly_seconds = 10"))
        rc_sec, out_sec = self.run_check(r_fz)
        self.assertEqual(rc_sec, 1, out_sec)
        self.assertIn("error: P00", out_sec)
        edit(r_fz, "rust-policy.toml", lambda t: t.replace("nightly_seconds = 10", "nightly_seconds = 2701"))
        rc_sec2, out_sec2 = self.run_check(r_fz)
        self.assertEqual(rc_sec2, 1, out_sec2)
        self.assertIn("error: P00", out_sec2)

        # Adopting "fuzz" with empty fuzz.dirs fails P00 (closes C-02 silent disable)
        self.assertFinding(
            lambda r: edit(r, "rust-policy.toml", lambda t: t.replace('"miri"]', '"miri", "fuzz"]')),
            "P00",
        )

        # fuzz dir with no [[bin]] fails P00 when fuzz is adopted
        r_empty = consumer()
        edit(r_empty, "fuzz/Cargo.toml", lambda _: '[package]\nname = "fuzz-empty"\nversion = "0.0.0"\nedition = "2024"\n')
        edit(r_empty, "fuzz/Cargo.lock", lambda _: "version = 4\n")
        edit(r_empty, "rust-policy.toml", lambda t: t.replace('"miri"]', '"miri", "fuzz"]') + '\n[fuzz]\ndirs = ["fuzz"]\n')
        rc_em, out_em = self.run_check(r_empty)
        self.assertEqual(rc_em, 1, out_em)
        self.assertIn("error: P00", out_em)
        self.assertIn("no [[bin]]", out_em)

        # 4. nextest.toml allowlist blocks experimental/scripts and slow-timeout.on-timeout = "pass" (closes C-04)
        for label, body in (
            ("experimental", 'experimental = ["setup-scripts"]\n'),
            ("top-scripts", '[scripts.setup.evil]\ncommand = "true"\n'),
            ("profile-scripts", '[profile.ci]\nscripts = [{ filter = "all()", setup = "evil" }]\n'),
            ("override-on-timeout", '[profile.ci]\n[[profile.ci.overrides]]\nfilter = "all()"\nslow-timeout = { period = "1s", on-timeout = "pass" }\n'),
        ):
            with self.subTest(nextest_block=label):
                self.assertFinding(lambda r, b=body: edit(r, ".config/nextest.toml", lambda _: b), "P05")

        # 5. nextest_ci_profile ignores stray nextest.toml (only reads <ws_dir>/.config/nextest.toml, closes C-09)
        r_stray = consumer()
        edit(r_stray, "nextest.toml", lambda _: '[profile.ci]\nretries = 0\n')
        commit(r_stray)
        self.assertEqual(policy(r_stray, "get", "nextest_ci_profile").stdout.strip(), "")

        # 6. P02 still catches lint lowering when workspace.dir moves (closes C-07)
        r_mv = consumer()
        edit(r_mv, "Cargo.toml", lambda t: t + '\nunwrap_used = "deny"\n')
        commit(r_mv, "base with unwrap_used")
        for rel_p in ("Cargo.toml", "Cargo.lock", "crates"):
            src = r_mv / rel_p
            dst = r_mv / "rust" / rel_p
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(dst))
        edit(r_mv, "rust/Cargo.toml", lambda t: t.replace('unwrap_used = "deny"\n', 'unwrap_used = "warn"\n'))
        edit(r_mv, "rust-policy.toml", lambda t: t.replace("[toolchain]", '[workspace]\ndir = "rust"\n\n[toolchain]').replace('"crates/', '"rust/crates/'))
        rc_mv, out_mv = self.run_check(r_mv, "--base", "HEAD^1")
        self.assertEqual(rc_mv, 1, out_mv)
        self.assertIn("error: P02", out_mv)
        self.assertIn("clippy::unwrap_used", out_mv)

    def test_v140_polyglot_ratchet_resolves_workspace_relative_spans(self):
        with tempfile.TemporaryDirectory(prefix="rp-poly-ratchet-") as td:
            r = pathlib.Path(td)
            (r / "rust/core/src").mkdir(parents=True)
            (r / "rust/Cargo.toml").write_text('[workspace]\nresolver = "3"\nmembers = ["core"]\n')
            (r / "rust/core/Cargo.toml").write_text(
                '[package]\nname = "poly-core"\nversion = "0.1.0"\nedition = "2024"\nrust-version = "1.85"\n'
            )
            (r / "rust/core/src/lib.rs").write_text("pub fn a() {}\npub fn b() {}\n")
            (r / "rust-policy.toml").write_text(
                'schema = 1\n[policy]\nowners = ["@org/core"]\n[workspace]\ndir = "rust"\n'
                '[toolchain]\nstable = "1.97.0"\nmsrv = "1.85"\nedition = "2024"\n'
                '[crates]\nlibraries = ["rust/core"]\nunsafe_allowed = []\n'
            )
            (r / "docs/rust-policy").mkdir(parents=True)
            (r / "docs/rust-policy/ratchet.toml").write_text(
                '[[ratchet]]\nlint = "missing_docs"\npackage = "poly-core"\nexception = "EXC-0001"\n[ratchet.files]\n'
            )
            (r / ".rust-policy").mkdir(parents=True)
            shutil.copy2(KIT / "tools/policy.py", r / ".rust-policy/policy.py")
            subprocess.run(["git", "init", "-q", "-b", "main"], cwd=r, check=True)
            subprocess.run(["cargo", "generate-lockfile", "--offline"], cwd=r / "rust", check=True, capture_output=True)

            manifest_abs = str((r / "rust/core/Cargo.toml").resolve())
            diag = "\n".join([
                json.dumps({
                    "reason": "compiler-message",
                    "manifest_path": manifest_abs,
                    "message": {
                        "level": "warning",
                        "code": {"code": "missing_docs"},
                        "spans": [{"file_name": "core/src/lib.rs", "is_primary": True, "line_start": 1, "column_start": 1}],
                    },
                }),
                json.dumps({
                    "reason": "compiler-message",
                    "manifest_path": manifest_abs,
                    "message": {
                        "level": "warning",
                        "code": {"code": "missing_docs"},
                        "spans": [{"file_name": "core/src/lib.rs", "is_primary": True, "line_start": 2, "column_start": 1}],
                    },
                }),
                json.dumps({"reason": "build-finished", "success": True}),
            ]) + "\n"
            diag_file = r / "clippy.json"
            diag_file.write_text(diag)

            # With 0 allowance, workspace-relative spans must be counted and fail the ratchet
            res_fail = policy(r, "ratchet", str(diag_file))
            self.assertEqual(res_fail.returncode, 1, res_fail.stdout + res_fail.stderr)
            self.assertIn("rust/core/src/lib.rs: 2 missing_docs warnings, ratchet allows 0", res_fail.stderr)

            # --init must record repo-relative path rust/core/src/lib.rs = 2
            res_init = policy(r, "ratchet", str(diag_file), "--init")
            self.assertEqual(res_init.returncode, 0, res_init.stdout + res_init.stderr)
            rat = tomllib.loads((r / "docs/rust-policy/ratchet.toml").read_text())
            self.assertEqual(rat["ratchet"][0]["files"], {"rust/core/src/lib.rs": 2})

            # Subsequent check with identical diagnostics passes cleanly
            res_ok = policy(r, "ratchet", str(diag_file))
            self.assertEqual(res_ok.returncode, 0, res_ok.stdout + res_ok.stderr)

    def test_v150_rust_1100_semver_cargo_lints_miri_floor_and_yaml_guards(self):
        def assert_clean(mutate):
            r = consumer()
            mutate(r)
            rc, out = self.run_check(r)
            self.assertEqual(rc, 0, out)

        # 1. Three-digit minor version P02 upgrades pass and downgrades fail (guards against lexicographical compare)
        r_ver = consumer()
        edit(r_ver, "rust-policy.toml", lambda t: t.replace('stable = "1.100.1"', 'stable = "1.97.0"'))
        edit(r_ver, "rust-toolchain.toml", lambda t: t.replace("1.100.1", "1.97.0"))
        commit(r_ver, "base 1.97.0")
        for old_v, new_v, expect_ok in (
            ("1.97.0", "1.100.0", True),
            ("1.100.0", "1.100.1", True),
            ("1.100.1", "1.99.0", False),
            ("1.100.1", "1.100.0", False),
        ):
            with self.subTest(transition=f"{old_v}->{new_v}"):
                edit(r_ver, "rust-policy.toml", lambda t, o=old_v, n=new_v: t.replace(f'stable = "{o}"', f'stable = "{n}"'))
                edit(r_ver, "rust-toolchain.toml", lambda t, o=old_v, n=new_v: t.replace(o, n))
                rc, out = self.run_check(r_ver, "--base", "HEAD^1")
                if expect_ok:
                    self.assertEqual(rc, 0, out)
                else:
                    self.assertEqual(rc, 1, out)
                    self.assertIn("error: P02", out)
                    self.assertIn("toolchain.stable goes down", out)
                    # Restore to 1.100.1 before next transition
                    edit(r_ver, "rust-policy.toml", lambda t, n=new_v: t.replace(f'stable = "{n}"', 'stable = "1.100.1"'))
                    edit(r_ver, "rust-toolchain.toml", lambda t, n=new_v: t.replace(n, "1.100.1"))
                    commit(r_ver, "restore 1.100.1")

        # 2. P00 & P06 with 3-digit minor MSRV (1.100) and strict clippy.toml string check
        r_msrv = consumer()
        edit(r_msrv, "rust-policy.toml", lambda t: t.replace('msrv = "1.85"', 'msrv = "1.100"'))
        edit(r_msrv, "Cargo.toml", lambda t: t.replace('rust-version = "1.85"', 'rust-version = "1.99"'))
        rc_low, out_low = self.run_check(r_msrv)
        self.assertEqual(rc_low, 1, out_low)
        self.assertIn("error: P06", out_low)
        edit(r_msrv, "Cargo.toml", lambda t: t.replace('rust-version = "1.99"', 'rust-version = "1.100"'))
        rc_eq, out_eq = self.run_check(r_msrv)
        self.assertEqual(rc_eq, 0, out_eq)
        self.assertEqual(policy(r_msrv, "get", "msrv").stdout.strip(), "1.100.0")
        # Unquoted TOML float msrv in clippy.toml must fail P06 (TOML parses 1.100 as 1.1; 1.85 as float 1.85)
        self.assertFinding(lambda r: edit(r, "clippy.toml", lambda t: t + "\nmsrv = 1.85\n"), "P06")
        self.assertFinding(lambda r: edit(r, "clippy.toml", lambda t: t + "\nmsrv = 1.100\n"), "P06")

        # 3. Rust 1.100 [workspace.lints.cargo] enforced by P04 and recognized in lint_enforced_without_ratchet
        add_cargo_allow = lambda r: edit(r, "Cargo.toml", lambda t: t + '\n[workspace.lints.cargo]\nunused_dependencies = "allow"\n')
        self.assertFinding(add_cargo_allow, "P04")
        assert_clean(lambda r: (
            add_cargo_allow(r),
            edit(r, "docs/rust-policy/exceptions.toml",
                 lambda t: t + exc("EXC-0001", "lint-config", "M02", "workspace", "cargo::unused_dependencies")),
        ))
        core_manifest = str((r_msrv / "crates/core/Cargo.toml").resolve())
        self.assertTrue(POLICY.lint_enforced_without_ratchet(
            "sample-core", "cargo::unused_dependencies",
            {"workspace": {"lints": {"cargo": {"unused_dependencies": "warn"}}}},
            {"workspace_members": ["p"], "packages": [{"id": "p", "name": "sample-core", "manifest_path": core_manifest}]},
            {},
        ))

        # 4. Cargo 1.100 min-publish-age passes P05; incompatible-publish-age and build.warnings fail P05
        assert_clean(lambda r: edit(r, ".cargo/config.toml", lambda _: '[registry]\nglobal-min-publish-age = "7 days"\n'))
        self.assertFinding(lambda r: edit(r, ".cargo/config.toml", lambda _: '[resolver]\nincompatible-publish-age = "allow"\n'), "P05")
        self.assertFinding(lambda r: edit(r, ".cargo/config.toml", lambda _: '[build]\nwarnings = "allow"\n'), "P05")

        # 5. Miri nightly floor (2026-09-22, PR #5337) enforced in P00
        self.assertFinding(lambda r: edit(r, "rust-policy.toml", lambda t: t.replace('nightly = "nightly-2026-10-15"', 'nightly = "nightly-2026-09-21"')), "P00")
        assert_clean(lambda r: edit(r, "rust-policy.toml", lambda t: t.replace('nightly = "nightly-2026-10-15"', 'nightly = "nightly-2026-09-22"')))

        # 6. Nextest profile-level slow-timeout.on-timeout = "pass" fails P05
        self.assertFinding(
            lambda r: edit(r, ".config/nextest.toml", lambda _: '[profile.ci]\nslow-timeout = { period = "1s", on-timeout = "pass" }\n'),
            "P05",
        )

        # 7. Shadow .config/deny.toml fails P11
        self.assertFinding(lambda r: edit(r, ".config/deny.toml", lambda _: "[advisories]\nyanked = \"allow\"\n"), "P11")

        # 8. YAML 1.1 unquoted 1.100 / 1.85 Rust versions fail P15; quoted versions pass
        self.assertFinding(
            lambda r: edit(r, ".github/workflows/extra.yml", lambda _: "name: x\non: push\njobs:\n  b:\n    runs-on: ubuntu-24.04\n    steps:\n      - uses: dtolnay/rust-toolchain@master\n        with:\n          toolchain: 1.100\n"),
            "P15",
        )
        self.assertFinding(
            lambda r: edit(r, ".github/workflows/extra.yml", lambda _: "name: x\non: push\nenv:\n  RUSTUP_TOOLCHAIN: 1.100\njobs:\n  b:\n    runs-on: ubuntu-24.04\n    steps:\n      - run: echo ok\n"),
            "P15",
        )
        assert_clean(
            lambda r: edit(r, ".github/workflows/extra.yml", lambda _: 'name: x\non: push\nenv:\n  RUSTUP_TOOLCHAIN: "1.100.1"\njobs:\n  b:\n    runs-on: ubuntu-24.04\n    steps:\n      - uses: dtolnay/rust-toolchain@master\n        with:\n          toolchain: "1.100"\n'),
        )

    def test_v150_hydrogen_audit_security_hardening(self):
        def assert_clean(mutate):
            r = consumer()
            mutate(r)
            rc, out = self.run_check(r)
            self.assertEqual(rc, 0, out)

        # 1. H01: schema = true, invalid calendar nightly, workspace.dir = "/" or "" rejected by P00
        self.assertFinding(lambda r: edit(r, "rust-policy.toml", lambda t: t.replace("schema = 1", "schema = true")), "P00")
        self.assertFinding(lambda r: edit(r, "rust-policy.toml", lambda t: t.replace('nightly = "nightly-2026-10-15"', 'nightly = "nightly-2026-99-99"')), "P00")
        self.assertFinding(lambda r: edit(r, "rust-policy.toml", lambda t: t + '\n[workspace]\ndir = "/"\n'), "P00")
        self.assertFinding(lambda r: edit(r, "rust-policy.toml", lambda t: t + '\n[workspace]\ndir = ""\n'), "P00")

        # 2. H02: stringify!(#![forbid(unsafe_code)]) cannot spoof has_crate_lint
        code, bare = POLICY.lex('const _: &str = stringify!(#![forbid(unsafe_code)]);\n')
        self.assertFalse(POLICY.has_crate_lint(code, bare, ("forbid",), "unsafe_code"))

        # 3. H03: deleting [adoption] entirely cannot silently drop checks in P02
        r_ad = consumer()
        edit(r_ad, "fuzz/Cargo.toml", lambda _: '[package]\nname = "fuzz-pkg"\nversion = "0.0.0"\nedition = "2024"\n\n[[bin]]\nname = "fuzz_it"\npath = "fuzz_targets/fuzz_it.rs"\n')
        edit(r_ad, "fuzz/fuzz_targets/fuzz_it.rs", lambda _: "fn main() {}\n")
        edit(r_ad, "fuzz/Cargo.lock", lambda _: "version = 4\n")
        edit(r_ad, ".github/CODEOWNERS", lambda t: t + "/fuzz/ @mbras/rust-policy-owners\n")
        edit(r_ad, "rust-policy.toml", lambda t: t.replace('"miri"]', '"miri", "fuzz"]') + '\n[fuzz]\ndirs = ["fuzz"]\n')
        commit(r_ad, "base with fuzz in adoption")
        edit(r_ad, "rust-policy.toml", lambda t: re.sub(r"\[adoption\][^\[]+", "", t))
        rc_ad, out_ad = self.run_check(r_ad, "--base", "HEAD^1")
        self.assertEqual(rc_ad, 1, out_ad)
        self.assertIn("error: P02", out_ad)
        self.assertIn("adoption.checks only grows", out_ad)

        # 4. H04a: duplicate/shadowed clippy.toml + .clippy.toml and non-string rustfmt edition fail P06
        self.assertFinding(lambda r: edit(r, ".clippy.toml", lambda _: "# shadow\n"), "P06")
        self.assertFinding(lambda r: edit(r, "rustfmt.toml", lambda t: t.replace('edition = "2024"', "edition = 2024")), "P06")

        # 5. H04b: sibling #[cfg(test)] mod t {} before pub mod prod { #![allow(...)] } fails P09
        self.assertFinding(
            lambda r: edit(r, "crates/core/src/lib.rs", lambda t: t + '\n#[cfg(test)] mod t {}\npub mod prod {\n    #![allow(dead_code, reason = "bypass")]\n}\n'),
            "P09",
        )

        # 6. H05 & H16: workflow_triggers flow/anchor/multiline bypasses and YAML matrix float 1.100 fail P15
        for label, wf in (
            ("next-line-flow", 'name: x\non:\n  ["pull_request_\\u0074arget"]\njobs:\n  b:\n    runs-on: ubuntu-24.04\n    steps:\n      - run: echo ok\n'),
            ("anchor-escaped", 'name: x\non:\n  - &t "pull_request_\\u0074arget"\njobs:\n  b:\n    runs-on: ubuntu-24.04\n    steps:\n      - run: echo ok\n'),
            ("matrix-float-list", 'name: x\non: push\njobs:\n  b:\n    runs-on: ubuntu-24.04\n    strategy:\n      matrix:\n        rust: [1.85, 1.100]\n    steps:\n      - run: echo ok\n'),
            ("flow-map-float", 'name: x\non: push\njobs:\n  b:\n    runs-on: ubuntu-24.04\n    steps:\n      - uses: dtolnay/rust-toolchain@master\n        with: { toolchain: 1.100 }\n'),
            ("block-list-float", 'name: x\non: push\njobs:\n  b:\n    runs-on: ubuntu-24.04\n    strategy:\n      matrix:\n        rust:\n          - 1.100\n    steps:\n      - run: echo ok\n'),
        ):
            with self.subTest(yaml_case=label):
                self.assertFinding(lambda r, body=wf: edit(r, ".github/workflows/extra.yml", lambda _: body), "P15")

        # Quoted matrix list & apostrophe comment must pass cleanly
        assert_clean(lambda r: edit(
            r, ".github/workflows/extra.yml",
            lambda _: 'name: Don\'t break # not pull_request_target\non: push\njobs:\n  b:\n    runs-on: ubuntu-24.04\n    strategy:\n      matrix:\n        rust: ["1.85", "1.100", "1.100.1"]\n    steps:\n      - run: echo ok\n',
        ))


    def test_v150_codex_b1_o1_o2_raw_mod_shebang_and_cfg_test_scopes(self):
        lib = "crates/core/src/lib.rs"

        def put(repo, rel, text):
            p = pathlib.Path(repo) / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8")

        def p09(mutate, expect, *needles):
            repo = consumer()
            mutate(repo)
            rc, out = self.run_check(repo)
            if expect:
                self.assertEqual(rc, 1, out)
                self.assertIn("error: P09 ", out)
                for needle in needles:
                    self.assertIn(needle, out)
            else:
                self.assertNotIn("error: P09 ", out)

        def decls(text, rel=None):
            def mutate(repo):
                edit(repo, lib, lambda t: t + "\n" + text)
                if rel:
                    put(repo, rel, "#![allow(dead_code)]\n")
            return mutate

        # B1: raw-identifier `mod` declarations count as production declarations
        gen = "crates/core/src/gen.rs"
        for label, text, rel, expect in (
            ("raw-cfg-pair", "#[cfg(test)]\nmod r#gen;\n#[cfg(not(test))]\nmod r#gen;\n", gen, True),
            ("mixed-plain-raw", "#[cfg(test)]\nmod gen;\n#[cfg(not(test))]\npub(crate) mod r#gen;\n", gen, True),
            ("mod-rs", "#[cfg(test)]\nmod r#gen;\n#[cfg(not(test))]\nmod r#gen;\n", "crates/core/src/gen/mod.rs", True),
            ("raw-test-only", "#[cfg(test)]\nmod r#gen;\n", gen, False),
            ("raw-test-path", '#[cfg(test)]\n#[path = "gen.rs"]\nmod r#gen;\n', gen, False),
        ):
            with self.subTest(b1=label):
                p09(decls(text, rel), expect, *([rel] if expect else []))

        # O1: a real shebang is blanked; `#![..]` in any spelling is never a shebang
        def shape(src):
            code, bare = POLICY.lex(src)
            nl = [i for i, c in enumerate(src) if c == "\n"]
            for out in (code, bare):
                self.assertEqual(len(out), len(src), repr(src))
                self.assertEqual([i for i, c in enumerate(out) if c == "\n"], nl, repr(src))
            return code, bare

        def attrs_of(src):
            code, bare = shape(src)
            return code, bare, list(POLICY.attributes(code, bare))

        code, bare, found = attrs_of("#!/usr/bin/env -S rust-script [draft\n#![warn(missing_docs)]\n")
        self.assertEqual([(a[0], a[4], POLICY.line_of(code, a[1])) for a in found], [(True, 0, 2)])
        self.assertTrue(POLICY.has_crate_lint(code, bare, ("warn",), "missing_docs"))

        code, bare = shape('#!/usr/bin/env -S cargo -Zscript "\nfn main() {}\n')
        self.assertIn("fn main() {}", code)
        self.assertIn("fn main() {}", bare)

        code, bare, found = attrs_of("#!/bin/sh /*\n#![deny(unsafe_code)]\n")
        self.assertEqual([(a[0], a[4]) for a in found], [(True, 0)])

        code, bare, found = attrs_of("\ufeff#!/x [\n#![warn(missing_docs)]\n")
        self.assertEqual(code[0], "\ufeff")
        self.assertEqual(code[1:7], " " * 6)
        self.assertEqual([(a[0], a[4]) for a in found], [(True, 0)])

        for offset, src in (
            (0, "#![deny(unsafe_code)]"),
            (0, "#!  [deny(x)]"),
            (0, "#!\n[deny(x)]"),
            (0, "#! /* c */ [deny(x)]"),
            (0, "#! // c\n[deny(x)]"),
            (1, "\ufeff#![deny(x)]"),
        ):
            with self.subTest(not_shebang=src):
                code, bare, found = attrs_of(src)
                self.assertEqual(code[offset:offset + 2], "#!")
                self.assertEqual([(a[0], a[1]) for a in found], [(True, offset)])

        self.assertEqual(POLICY.lex("#!"), ("  ", "  "))
        self.assertEqual(POLICY.lex("fn a(){}\n#!x"), ("fn a(){}\n#!x",) * 2)

        # O2: P09 walks every enclosing #[cfg(test)] module scope
        group = sorted(POLICY.GROUP_LINTS)[0]
        self.assertIn(group, POLICY.GROUP_LINTS)
        cases = (
            (False, '#[cfg(test)]\nmod tests {\n    mod nested {\n        #![allow(dead_code, reason = "fixtures")]\n    }\n}\n'),
            (False, "#[cfg(test)]\nmod tests { mod a { mod b { #![allow(dead_code)] } } }\n"),
            (False, "#[cfg(test)]\nmod tests { fn f() { #![allow(unused_variables)] } }\n"),
            (False, "#[cfg(test)]\nmod tests { #[allow(dead_code)]\n mod fixtures {} }\n"),
            (False, "#[cfg(test)]\nmod tests { #![allow(dead_code)] }\n"),
            (True, "#[cfg(test)] mod t {}\npub mod prod {\n    #![allow(dead_code)]\n}\n"),
            (True, "#[cfg(test)] mod t { mod i {} }\npub mod prod { mod nested { #![allow(dead_code)] } }\n"),
            (True, "#[cfg(test)]\nfn helper() {}\nmod prod { mod n { #![allow(dead_code)] } }\n"),
            (True, 'const S: &str = "#[cfg(test)] mod t {";\nmod prod { #![allow(dead_code)] }\n'),
            (True, "#[cfg(not(test))]\nmod x { mod y { #![allow(dead_code)] } }\n"),
            (True, '#[cfg(any(test, feature = "f"))]\nmod x { mod y { #![allow(dead_code)] } }\n'),
            (True, f"#[cfg(test)]\nmod tests {{ mod n {{ #![allow({group})] }} }}\n"),
            (True, "#[cfg(test)]\nmod tests { mod n { #![rustfmt::skip] } }\n"),
        )
        for expect, text in cases:
            with self.subTest(o2=text):
                p09(decls(text), expect)

    def test_v150_codex_b3_base_members_and_renames(self):
        lint = '[lints.rust]\nmissing_docs = "deny"\n'
        pad = "".join(f'pad{n} = "padding-line-{n}"\n' for n in range(8))

        def pkg(name, lints="", padding=False):
            body = f'[package]\nname = "{name}"\nversion = "0.1.0"\nedition = "2021"\n'
            if padding:
                body += "\n[package.metadata.pad]\n" + pad
            return body + "\n" + lints

        def put(repo, path, text):
            f = pathlib.Path(repo) / path
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(text)
            if path.endswith("Cargo.toml"):
                src = f.parent / "src" / "lib.rs"
                if not src.exists():
                    src.parent.mkdir(parents=True, exist_ok=True)
                    src.write_text("")

        def git_(repo, *args):
            subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)

        def set_ws(repo, members, exclude=()):
            f = pathlib.Path(repo) / "Cargo.toml"
            t = re.sub(r"(?ms)^(members|exclude)\s*=\s*\[.*?\]\s*\n", "", f.read_text())
            t = t.replace("[workspace]\n", f"[workspace]\nmembers = {json.dumps(list(members))}\nexclude = {json.dumps(list(exclude))}\n", 1)
            f.write_text(t)

        def run(base_fn, head_fn):
            repo = consumer()
            for d in ("crates", "examples", "fixtures"):
                shutil.rmtree(pathlib.Path(repo) / d, ignore_errors=True)
            base_fn(repo)
            commit(repo)
            head_fn(repo)
            commit(repo)
            r = policy(repo, "check", "--base", "HEAD^1", ci=True)
            return r.stdout + r.stderr

        def p02(out, path):
            return [ln for ln in out.splitlines() if "P02" in ln and path in ln]

        # N1: excluded base manifest with the same name as a new member is not compared
        def n1_base(repo):
            set_ws(repo, ["crates/*"], ["examples/tool"])
            put(repo, "examples/tool/Cargo.toml", pkg("tool", lint))

        def n1_head(repo):
            put(repo, "crates/new/Cargo.toml", pkg("tool"))

        self.assertEqual(p02(run(n1_base, n1_head), "crates/new/Cargo.toml"), [])

        # N2: non-member fixture manifests (ambiguous names) are not compared
        def n2_base(repo):
            set_ws(repo, ["crates/*"])
            put(repo, "fixtures/a/Cargo.toml", pkg("tool", lint))
            put(repo, "fixtures/b/Cargo.toml", pkg("tool", lint))

        def n2_head(repo):
            put(repo, "crates/tool/Cargo.toml", pkg("tool"))

        self.assertEqual(p02(run(n2_base, n2_head), "crates/tool/Cargo.toml"), [])

        # N3: glob-matched base dir listed in exclude is not a member
        def n3_base(repo):
            set_ws(repo, ["crates/*"], ["crates/legacy"])
            put(repo, "crates/legacy/Cargo.toml", pkg("shared", lint))

        def n3_head(repo):
            put(repo, "crates/shared/Cargo.toml", pkg("shared"))

        self.assertEqual(p02(run(n3_base, n3_head), "crates/shared/Cargo.toml"), [])

        # N4: git mv of an excluded example into workspace must not use the excluded manifest as P02 baseline
        def n4_base(repo):
            set_ws(repo, ["crates/*"], ["examples/tool"])
            put(repo, "examples/tool/Cargo.toml", pkg("tool", lint, padding=True))

        def n4_head(repo):
            (pathlib.Path(repo) / "crates").mkdir(exist_ok=True)
            git_(repo, "mv", "examples/tool", "crates/tool")
            put(repo, "crates/tool/Cargo.toml", pkg("tool", "[lints]\nworkspace = true\n", padding=True))

        self.assertEqual(p02(run(n4_base, n4_head), "crates/tool/Cargo.toml"), [])

        # P1: git rename of a member manifest keeps the comparison (package renamed, so only rename detection can match)
        def p1_base(repo):
            set_ws(repo, ["crates/*"])
            put(repo, "crates/old/Cargo.toml", pkg("old", lint, padding=True))

        def p1_head(repo):
            git_(repo, "mv", "crates/old", "crates/new")
            put(repo, "crates/new/Cargo.toml", pkg("renamed", "", padding=True))

        self.assertTrue(p02(run(p1_base, p1_head), "crates/new/Cargo.toml"))

        # P2: deleted base member and new member with the same name, dissimilar content: unique-name fallback
        def p2_base(repo):
            set_ws(repo, ["crates/*"])
            put(repo, "crates/a/Cargo.toml", pkg("foo", lint))

        def p2_head(repo):
            shutil.rmtree(pathlib.Path(repo) / "crates/a")
            put(repo, "crates/b/Cargo.toml", pkg("foo", padding=True))

        self.assertTrue(p02(run(p2_base, p2_head), "crates/b/Cargo.toml"))

        # P3: non-virtual base root package with deny lints becomes virtual root plus crates/app
        state = {}

        def p3_base(repo):
            set_ws(repo, ["crates/*"])
            state["orig"] = (pathlib.Path(repo) / "Cargo.toml").read_text()
            put(repo, "Cargo.toml", state["orig"] + "\n" + pkg("app", lint))

        def p3_head(repo):
            put(repo, "Cargo.toml", state["orig"])
            put(repo, "crates/app/Cargo.toml", pkg("app"))

        self.assertTrue(p02(run(p3_base, p3_head), "crates/app/Cargo.toml"))


    def test_v150_codex_b4_workflow_triggers_flow(self):
        wt = POLICY.workflow_triggers
        clean = (
            ("on: {push: {branches: ['main', 'release/**']}}", {"push"}),
            ('on: {push: {branches: [main, "release/**"]}, pull_request: {types: [opened]}}',
             {"push", "pull_request"}),
            ("on: {push: {branches: ['main',\n    'release/**']},\n  workflow_dispatch: {}}",
             {"push", "workflow_dispatch"}),
            ("on:\n  {push: {branches: ['a,b', '}']}, schedule: [{cron: '0 0 * * *'}]}",
             {"push", "schedule"}),
            ("on:\n  push: {branches: [main,\n      dev]}\n  workflow_dispatch:",
             {"push", "workflow_dispatch"}),
            ("on: [push, 'pull_request']", {"push", "pull_request"}),
        )
        for text, want in clean:
            with self.subTest(clean=text):
                self.assertEqual(wt(text), (want, set()))
        for text in ("on: {pull_request_target: {types: [opened]}}", "on:\n  [pull_request_target]"):
            with self.subTest(detected=text):
                self.assertIn("pull_request_target", wt(text)[0])
        unsupported_cases = (
            'on: {"pull_request\\u005ftarget": {}}',
            "on: {*t : {}}",
            "on: *a",
            "on: {push: {branches: ['main']}",
            "on: ['pull_\n  request_target']",
            "on: [{push: {}}]",
            "on: {? push}",
        )
        for text in unsupported_cases:
            with self.subTest(unsupported=text):
                self.assertTrue(wt(text)[1])

        def mutate(repo):
            p = pathlib.Path(repo) / ".github/workflows/b4-flow.yml"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("name: flow\non: {push: {branches: ['main', 'release/**']}}\njobs:\n  b:\n    runs-on: ubuntu-24.04\n    steps:\n      - run: echo ok\n")

        repo = consumer()
        mutate(repo)
        rc, out = self.run_check(repo)
        self.assertEqual(rc, 0, out)

    def test_v150_codex_b5_yaml_float_scanner(self):
        scan = POLICY.yaml_unquoted_float_versions
        flagged = (
            ("rust: 1.100", [1]),
            ("toolchain: 1.70 # pin", [1]),
            ("  - rust: 1.100", [1]),
            ("env: {RUSTUP_TOOLCHAIN: &rust_version 1.100}", [1]),
            ("RUSTUP_TOOLCHAIN: &v 1.100", [1]),
            ("rust: [stable, 1.100]", [1]),
            ("matrix: {include: [{rust: 1.100}]}", [1]),
            ("matrix: {rust: [stable,\n  1.100]}", [2]),
            ("toolchain:\n  - stable\n  - &x 1.100", [3]),
            ("rust:\n  1.100", [2]),
            ("rust:\n  [1.100]", [2]),
            ("'rust-version': !!float 1.100", [1]),
            ("- run: |\n    echo\n  toolchain: 1.100", [3]),
        )
        for text, expect in flagged:
            with self.subTest(flag=text):
                self.assertEqual(scan(text), expect)
        clean = (
            "- run: |\n    printf '%s\\n' '{rust: 1.100}'",
            "run: >-\n  rust: 1.100",
            "run: |2+\n    rust: 1.100",
            "run: echo {rust: 1.100}",
            'run: "{rust: 1.100}"',
            "- '{rust: 1.100}'",
            'rust: "1.100"',
            "rust: '1.100'",
            "rust: !!str 1.100",
            "rust: 1.100.0",
            "rust: stable",
            "rust: *anchor",
            "version: 1.100",
        )
        for text in clean:
            with self.subTest(clean=text):
                self.assertEqual(scan(text), [])

        def put(body):
            def mutate(repo):
                p = pathlib.Path(repo) / ".github/workflows/b5-scan.yml"
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(body)
            return mutate

        repo = consumer()
        put("on: push\njobs:\n  t:\n    steps:\n      - run: |\n          printf '%s\\n' '{rust: 1.100}'\n")(repo)
        rc, out = self.run_check(repo)
        self.assertEqual(rc, 0, out)
        out = self.assertFinding(put("on: push\nenv: {RUSTUP_TOOLCHAIN: &rust_version 1.100}\n"), "P15")
        self.assertIn("unquoted two-part Rust version", out)

    def test_v151_implicit_path_dep_members_and_linear_yaml_scanning(self):
        import time

        lint = '[lints.clippy]\nunwrap_used = "deny"\n'
        pad = "".join(f'pad{n} = "padding-line-{n}"\n' for n in range(8))

        def pkg(name, deps="", lints="", padding=False):
            body = f'[package]\nname = "{name}"\nversion = "0.1.0"\nedition = "2024"\n'
            if padding:
                body += "\n[package.metadata.pad]\n" + pad
            if deps:
                body += "\n[dependencies]\n" + deps
            return body + "\n" + lints

        def put(repo, path, text):
            f = pathlib.Path(repo) / path
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(text)
            if path.endswith("Cargo.toml"):
                src = f.parent / "src" / "lib.rs"
                if not src.exists():
                    src.parent.mkdir(parents=True, exist_ok=True)
                    src.write_text("")

        def run_standalone(base_fn, head_fn):
            repo = consumer()
            for d in ("crates", "domain", "leaf", "nested"):
                shutil.rmtree(pathlib.Path(repo) / d, ignore_errors=True)
            edit(repo, "rust-policy.toml", lambda t: t.replace('ci = "reusable"', 'ci = "standalone"'))
            (pathlib.Path(repo) / "Cargo.toml").write_text('[workspace]\nresolver = "2"\nmembers = ["crates/app"]\n')
            base_fn(repo)
            commit(repo)
            head_fn(repo)
            commit(repo)
            r = policy(repo, "check", "--base", "HEAD^1", ci=True)
            return r.stdout + r.stderr

        def p02(out, path):
            return [ln for ln in out.splitlines() if "P02" in ln and path in ln]

        # Implicit path-dep member (and transitive leaf) detected on rename/move
        def imp_base(repo):
            put(repo, "crates/app/Cargo.toml", pkg("app", deps='domain = { path = "../../domain" }\n'))
            put(repo, "domain/Cargo.toml", pkg("domain", deps='leaf = { path = "../leaf" }\n', lints=lint, padding=True))
            put(repo, "leaf/Cargo.toml", pkg("leaf", lints=lint))

        def imp_head(repo):
            shutil.rmtree(pathlib.Path(repo) / "domain")
            shutil.rmtree(pathlib.Path(repo) / "leaf")
            put(repo, "crates/app/Cargo.toml", pkg("app", deps='domain = { path = "../domain-moved" }\n'))
            put(repo, "crates/domain-moved/Cargo.toml", pkg("domain", deps='leaf = { path = "../leaf-moved" }\n', padding=True))
            put(repo, "crates/leaf-moved/Cargo.toml", pkg("leaf"))

        out_imp = run_standalone(imp_base, imp_head)
        self.assertTrue(p02(out_imp, "crates/domain-moved/Cargo.toml"), out_imp)
        self.assertTrue(p02(out_imp, "crates/leaf-moved/Cargo.toml"), out_imp)

        # Workspace-inherited path dependency (`workspace = true`) also recognized as implicit base member
        def ws_dep_base(repo):
            (pathlib.Path(repo) / "Cargo.toml").write_text(
                '[workspace]\nresolver = "2"\nmembers = ["crates/app"]\n\n'
                '[workspace.dependencies]\ndomain = { path = "domain" }\n'
            )
            put(repo, "crates/app/Cargo.toml", pkg("app", deps="domain = { workspace = true }\n"))
            put(repo, "domain/Cargo.toml", pkg("domain", lints=lint))

        def ws_dep_head(repo):
            shutil.rmtree(pathlib.Path(repo) / "domain")
            (pathlib.Path(repo) / "Cargo.toml").write_text(
                '[workspace]\nresolver = "2"\nmembers = ["crates/app"]\n\n'
                '[workspace.dependencies]\ndomain = { path = "crates/domain-new" }\n'
            )
            put(repo, "crates/domain-new/Cargo.toml", pkg("domain"))

        out_ws_dep = run_standalone(ws_dep_base, ws_dep_head)
        self.assertTrue(p02(out_ws_dep, "crates/domain-new/Cargo.toml"), out_ws_dep)

        # Nested [workspace] path dependency is NOT an implicit member of the outer workspace
        def nested_base(repo):
            put(repo, "crates/app/Cargo.toml", pkg("app", deps='ext = { path = "../../nested/ext" }\n'))
            (pathlib.Path(repo) / "nested").mkdir(parents=True, exist_ok=True)
            (pathlib.Path(repo) / "nested/Cargo.toml").write_text('[workspace]\nresolver = "2"\nmembers = ["ext"]\n')
            put(repo, "nested/ext/Cargo.toml", pkg("ext", lints=lint))

        def nested_head(repo):
            shutil.rmtree(pathlib.Path(repo) / "nested")
            put(repo, "crates/app/Cargo.toml", pkg("app", deps='ext = { path = "../ext" }\n'))
            put(repo, "crates/ext/Cargo.toml", pkg("ext"))

        out_nested = run_standalone(nested_base, nested_head)
        self.assertEqual(p02(out_nested, "crates/ext/Cargo.toml"), [], out_nested)

        # Linear collect_flow & non-backtracking YAML_KEY (L2-001)
        t0 = time.perf_counter()
        self.assertEqual(POLICY.yaml_unquoted_float_versions("a: [\n" + ("  1,\n" * 10000)), [])
        self.assertLess(time.perf_counter() - t0, 1.0)

        t1 = time.perf_counter()
        self.assertIsNone(POLICY.YAML_KEY.match("a" + (" " * 50000) + "b"))
        self.assertLess(time.perf_counter() - t1, 0.2)

        # Multiline backslash-escaped newline in double-quoted flow scalar stays consistent
        st, items, i_end, _end, _buf = POLICY.collect_flow(['["foo\\', 'bar", 1]'], 0, 0)
        self.assertEqual((st, i_end, len(items)), ("ok", 1, 2))


class Tables(unittest.TestCase):
    def test_rules_table_matches_guide(self):
        rules = tomllib.loads((KIT / "guide/rules.toml").read_text())
        self.assertEqual({k: v["exception"] for k, v in rules.items() if k.startswith("M")}, POLICY.RULES)
        guide = (KIT / "guide/rust-guide.md").read_text()
        self.assertEqual(len(re.findall(r"(?m)^\| M\d\d \|", guide)), 34)

    def test_agents_block_size_and_imports(self):
        block = (KIT / "templates/AGENTS.block.md").read_text()
        self.assertLess(len(block.encode()), 6 * 1024)
        outside_code = re.sub(r"`[^`]*`", "", block)
        self.assertNotIn("@", outside_code, "Claude Code would read @path as an import")

    def test_codeowners_template_covers_protected_paths(self):
        block = (KIT / "templates/CODEOWNERS.block").read_text()
        patterns = {l.split()[0] for l in block.splitlines() if l.strip() and not l.startswith("#")}
        self.assertEqual(patterns, set(POLICY.PROTECTED))

    def test_mask_functions_agree(self):
        sys.path.insert(0, str(KIT / "scripts"))
        import kit
        sample = (KIT / "templates/.github/workflows/rust-policy.yml").read_text()
        self.assertEqual(kit.mask_caller(sample), POLICY.mask_caller(sample))


if __name__ == "__main__":
    template()
    unittest.main(verbosity=1)
