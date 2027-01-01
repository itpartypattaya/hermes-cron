"""Contract check against a real Hermes core: the core's own code writes the cron store, the doctor reads it.

The unit tests in tests/ build jobs.json and executions.db by hand, so a format change in Hermes would leave
them green while the doctor stops seeing what it looks for. Here `hermes cron create / pause / run` and the
core's ticker functions write a real store (no-agent script jobs: no network, no model keys), and the doctor
must read all of it: a healthy store gives no findings, a broken one gives exactly the findings its faults
call for.

Needs Hermes core importable by this interpreter (`python -m hermes_cli.main`) and the `hermes` CLI on PATH
or in HERMES_BIN; CI installs the latest core release (the `core-contract` job). Not part of
`python -m unittest discover -s tests`: run `python -m unittest discover -s contract -v`.
"""
import importlib.util
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path


DOCTOR = Path(__file__).parents[1] / "skills" / "hermes-cron" / "scripts" / "cron-doctor.py"
FAIL_ERROR = "disk check failed"
# What the core gets of the caller's environment. Not the rest: a bot token there would make the undeliverable test
# message deliverable, and the marks of a gateway this terminal belongs to would choose another home.
PASSED_ON = {"PATH", "PATHEXT", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "HOME", "USERPROFILE", "APPDATA",
             "LOCALAPPDATA", "PROGRAMDATA", "TEMP", "TMP", "TMPDIR", "LANG", "LC_ALL", "PYTHONPATH", "VIRTUAL_ENV",
             "PYTHONDONTWRITEBYTECODE", "HERMES_BIN"}


def environment(home, marks=None):
    # Without the switch the core fetches a Python of its own while the test runs, and from then on refuses to run
    # scripts: this install has no dependency environment beside it, as a real one does.
    env = {name: value for name, value in os.environ.items() if name.upper() in PASSED_ON}
    return env | {"HERMES_HOME": str(home), "PYTHONIOENCODING": "utf-8", "NO_COLOR": "1",
                  "HERMES_DISABLE_LAZY_INSTALLS": "1"} | (marks or {})


def core(home, *args, ok=(0,), marks=None):
    """`hermes <args>` through this interpreter, so the core under test is the one importable here."""
    result = subprocess.run([sys.executable, "-m", "hermes_cli.main", *args], env=environment(home, marks),
                            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
    if result.returncode not in ok:
        raise AssertionError(f"hermes {' '.join(args)} failed ({result.returncode}):\n"
                             f"{result.stdout}\n{result.stderr}")
    return result.stdout


def core_code(home, code, env=None):
    """Run `code` with the core's modules, bound to `home` like a gateway process of that profile."""
    result = subprocess.run([sys.executable, "-c", code], env=env or environment(home), capture_output=True,
                            text=True, encoding="utf-8", errors="replace", timeout=120)
    if result.returncode != 0:
        raise AssertionError(f"core code failed ({result.returncode}):\n{code}\n{result.stdout}\n{result.stderr}")
    return result.stdout


def create(home, name, script, deliver="local", *extra, schedule="every 1h", marks=None):
    output = core(home, "cron", "create", schedule, "--name", name, "--no-agent", "--script", script,
                  "--deliver", deliver, *extra, marks=marks)
    match = re.search(r"Created job: (\S+)", output)
    if not match:
        raise AssertionError(f"no job id in `hermes cron create` output:\n{output}")
    return match.group(1)


def new_home():
    home = Path(tempfile.mkdtemp(prefix="cron-contract-"))
    (home / "scripts").mkdir()
    (home / "scripts" / "hello.py").write_text('print("report ready")\n', encoding="utf-8")
    (home / "scripts" / "fail.py").write_text(
        f'import sys\nprint("{FAIL_ERROR}", file=sys.stderr)\nsys.exit(3)\n', encoding="utf-8")
    return home


def doctor(home, *args, builtin=False, marks=None):
    command = [sys.executable, str(DOCTOR), "--json", *args, *([] if builtin else ["--no-builtin"])]
    result = subprocess.run(command, env=environment(home, marks), capture_output=True, text=True, encoding="utf-8",
                            errors="replace", timeout=300)
    try:
        data = json.loads(result.stdout)
    except ValueError:
        raise AssertionError(f"doctor printed no JSON ({result.returncode}):\n{result.stdout}\n{result.stderr}")
    return result.returncode, data


def doctor_module():
    spec = importlib.util.spec_from_file_location("cron_doctor", DOCTOR)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def hermes_binary():
    return os.environ.get("HERMES_BIN") or shutil.which("hermes")


class HealthyStore(unittest.TestCase):
    """A store with nothing wrong in it: everything read, nothing reported."""

    @classmethod
    def setUpClass(cls):
        cls.home = new_home()
        cls.ok_id = create(cls.home, "report", "hello.py")
        cls.paused_id = create(cls.home, "on hold", "hello.py")
        core(cls.home, "cron", "run", cls.ok_id)
        core(cls.home, "cron", "pause", cls.paused_id)
        # What the gateway ticker writes after a good tick.
        core_code(cls.home, "from cron.jobs import record_ticker_heartbeat; record_ticker_heartbeat(success=True)")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.home, ignore_errors=True)

    def test_store_journal_mode_is_one_the_doctor_reads(self):
        # Hermes creates a new database in WAL, except with an SQLite that has the WAL-reset bug (before 3.51.3,
        # as on the Linux CI runner): then in DELETE. A database that is already WAL stays WAL either way.
        with sqlite3.connect(self.home / "cron" / "executions.db") as connection:
            self.assertIn(connection.execute("pragma journal_mode").fetchone()[0], ("wal", "delete"))

    def test_no_findings_and_everything_read(self):
        code, data = doctor(self.home)
        self.assertEqual(data["findings"], [], data)
        self.assertEqual(code, 0)
        self.assertEqual(data["notes"], [
            "built-in doctor not run (disabled with --no-builtin) — basic checks were done here"])
        self.assertEqual(data["summary"], {"total": 2, "enabled": 1, "half-paused": 0, "paused": 1,
                                           "disabled": 0, "completed": 0, "error": 0})
        states = {job["id"]: (job["name"], job["state"], job["last_status"]) for job in data["jobs"]}
        self.assertEqual(states, {self.ok_id: ("report", "enabled", "ok"),
                                  self.paused_id: ("on hold", "paused", None)})
        scheduler = data["scheduler"]
        self.assertLess(scheduler["heartbeat_age_seconds"], 120)
        self.assertLess(scheduler["success_age_seconds"], 120)
        self.assertIsInstance(scheduler["heartbeat_pid"], int)
        self.assertIsNone(scheduler["last_tick_error"])

    def test_run_history_of_a_job(self):
        code, data = doctor(self.home, "--job", self.ok_id)
        self.assertEqual(code, 0, data)
        self.assertEqual((data["history_problems"], data["history_notes"]), ([], []))
        [detail] = data["jobs"]
        [run] = detail["runs"]
        self.assertEqual(run["status"], "completed")
        self.assertEqual(run["delivery_outcome"], "suppressed")  # deliver=local
        self.assertEqual(run["error"], "")
        for field in ("claimed_at", "started_at", "finished_at"):
            self.assertRegex(run[field] or "", r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}", field)

    def test_with_the_builtin_doctor(self):
        binary = hermes_binary()
        self.assertIsNotNone(binary, "hermes CLI not found: put it on PATH or set HERMES_BIN")
        code, data = doctor(self.home, builtin=True)
        self.assertTrue(data["builtin"]["ran"], data["builtin"])
        self.assertEqual(data["builtin"]["exit_code"], 0, data["builtin"]["output"])
        self.assertEqual((code, data["findings"]), (0, []), data)


class BrokenStore(unittest.TestCase):
    """A store with real faults, written the way Hermes writes them: each must show, nothing else."""

    @classmethod
    def setUpClass(cls):
        cls.home = new_home()
        cls.failing = [create(cls.home, f"fails {n}", "fail.py") for n in (1, 2, 3)]
        cls.undelivered = create(cls.home, "undelivered", "hello.py", "telegram:12345")
        for job_id in cls.failing + [cls.failing[0], cls.undelivered]:
            core(cls.home, "cron", "run", job_id, ok=(0, 1))  # 1: the run failed, as it should
        core_code(cls.home, "from cron.jobs import record_ticker_heartbeat, record_ticker_error; "
                            "record_ticker_heartbeat(success=True); record_ticker_error('contract tick error')")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.home, ignore_errors=True)

    def expected(self):
        first = self.failing[0]
        patterns = [
            r"the last tick failed \(.+\): contract tick error",
            rf"the same error failed 3 jobs in the last 24 h \(4 runs, .+\).+{FAIL_ERROR}",
            rf'{first} "fails 1": 2 failed runs in a row',
            rf'{self.undelivered} "undelivered": result not delivered — .*telegram',
            rf'{self.undelivered} "undelivered": latest completed run \(.+\) was not delivered '
            r"\(delivery_outcome=(failed|not_configured)\)",
            # Since 1.0.0 a refused delivery opens an incident of its own (cron/delivery_outcome.py).
            rf'open incident \S+ — {self.undelivered} "undelivered": output delivery to telegram:12345 failed',
        ]
        for n, job_id in enumerate(self.failing, 1):
            patterns += [rf'{job_id} "fails {n}": last run — error: .*{FAIL_ERROR}',
                         rf'open incident \S+ — {job_id} "fails {n}": .*{FAIL_ERROR}']
        return patterns

    def test_each_fault_is_found_once_and_nothing_else(self):
        code, data = doctor(self.home)
        self.assertEqual(code, 1, data)
        findings = data["findings"]
        for pattern in self.expected():
            hits = [item for item in findings if re.search(pattern, item, re.DOTALL)]
            self.assertEqual(len(hits), 1, f"{pattern!r} in {json.dumps(findings, indent=1)}")
        unexpected = [item for item in findings
                      if not any(re.search(pattern, item, re.DOTALL) for pattern in self.expected())]
        self.assertEqual(unexpected, [])
        self.assertEqual(data["notes"], [
            "built-in doctor not run (disabled with --no-builtin) — basic checks were done here"])
        self.assertEqual(sorted(item["job_id"] for item in data["incidents"]), sorted([*self.failing, self.undelivered]))
        self.assertEqual(data["scheduler"]["last_tick_error"], "contract tick error")

    def test_failed_runs_of_a_job(self):
        code, data = doctor(self.home, "--job", self.failing[0])
        self.assertEqual(code, 1)
        self.assertEqual((data["history_problems"], data["history_notes"]), ([], []))
        runs = data["jobs"][0]["runs"]
        self.assertEqual([run["status"] for run in runs], ["failed", "failed"])
        self.assertTrue(all(FAIL_ERROR in run["error"] for run in runs), runs)
        self.assertGreater(runs[0]["claimed_at"], runs[1]["claimed_at"])  # newest first


class FinishedOneShots(unittest.TestCase):
    """What Hermes keeps of a one-shot after its run: the record the doctor must not take for a healthy one."""

    @classmethod
    def setUpClass(cls):
        cls.home = new_home()
        cls.fine, cls.failed, cls.undelivered = (
            create(cls.home, name, "hello.py", schedule="in 1h") for name in ("fine", "failed", "undelivered"))
        core_code(cls.home, "from cron.jobs import mark_job_run, record_ticker_heartbeat\n"
                            f"assert mark_job_run({cls.fine!r}, True)\n"
                            f"assert mark_job_run({cls.failed!r}, False, 'provider down')\n"
                            f"assert mark_job_run({cls.undelivered!r}, True, delivery_error='chat not found')\n"
                            "record_ticker_heartbeat(success=True)")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.home, ignore_errors=True)

    def test_failed_and_undelivered_are_found_and_the_good_one_is_not(self):
        binary = hermes_binary()
        self.assertIsNotNone(binary, "hermes CLI not found: put it on PATH or set HERMES_BIN")
        for builtin in (False, True):  # the built-in doctor passes over finished jobs
            code, data = doctor(self.home, builtin=builtin)
            self.assertEqual(data["summary"]["completed"], 3, data["summary"])
            self.assertEqual(code, 1, data)
            findings = "\n".join(data["findings"])
            self.assertEqual(len(data["findings"]), 2, findings)
            self.assertIn(f'{self.failed} "failed": last run — error: provider down', findings)
            self.assertIn(f'{self.undelivered} "undelivered": result not delivered — chat not found', findings)
        self.assertEqual(doctor(self.home, "--job", self.fine)[0], 0)
        self.assertEqual(doctor(self.home, "--job", self.undelivered)[0], 1)


class WordsTheDoctorLooksFor(unittest.TestCase):
    """Some states have no field of their own: the doctor knows them by the text Hermes writes. A rewording in
    core (1.0.0 changed the parked-delivery one) turns this red instead of a parked delivery into a failure."""

    @classmethod
    def setUpClass(cls):
        cls.doctor = doctor_module()
        cls.home = new_home()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.home, ignore_errors=True)

    def test_parked_bot_chat_delivery(self):
        for why in ("target profile not running", "target owner busy (draining)"):
            text = core_code(self.home, "from pathlib import Path\n"
                                        "from cron.bot_chat_legacy import park\n"
                                        "print(park({'id': 'j1', 'execution_id': 'e1'}, 'a1b2', 'out', Path('.'), "
                                        f"'bot-chat:work', for_failure=False, why={why!r}))").strip()
            self.assertEqual(self.doctor.delivery_error({"last_delivery_error": text}), (True, ""), text)

    def test_agent_jobs_skipped_without_a_gateway(self):
        core_code(self.home, "from cron.jobs import create_job, load_jobs\n"
                             "from cron.scheduler_gateway_gate import refuse_agent_jobs_without_gateway\n"
                             "for name in ('one', 'two'):\n"
                             "    create_job(prompt='Say hello.', schedule='every 1h', name=name, deliver='local')\n"
                             "assert refuse_agent_jobs_without_gateway(load_jobs()) == []")
        _, data = doctor(self.home)
        self.assertEqual(len((data["skipped_fires"] or {}).get("jobs", [])), 2, data)
        self.assertIn("not running", " ".join(data["skipped_fires"]["states"]))

    def test_other_texts_are_still_in_the_source(self):
        root = Path(core_code(self.home, "import cron; print(cron.__path__[0])").strip()).parent
        files = [*(root / "cron").glob("*.py"), *(root / "gateway").glob("*.py"), root / "hermes_cli" / "cron.py"]
        source = "\n".join(path.read_text(encoding="utf-8") for path in files).lower()
        phrases = (*self.doctor.AUTO_PAUSE_REASONS, *self.doctor.RESTART_ERRORS, self.doctor.BUILTIN_FOUND,
                   "restart-safe systemd scope could not be created", "canonical cron session store",
                   "cron external worker exited before ownership acknowledgement", "cron admission missing")
        self.assertEqual([phrase for phrase in phrases if phrase not in source], [])


class RulesTheDoctorRepeats(unittest.TestCase):
    def test_default_home(self):
        user = Path(tempfile.mkdtemp(prefix="cron-contract-user-"))
        self.addCleanup(shutil.rmtree, user, True)
        for suffix in ("", "-beta"):
            env = environment(user) | {"HOME": str(user), "USERPROFILE": str(user), "LOCALAPPDATA": str(user / "Local"),
                                       "HERMES_DATA_DIR_SUFFIX": suffix}
            env.pop("HERMES_HOME", None)
            expected = core_code(user, "from hermes_constants import get_process_hermes_home as home; print(home())",
                                 env=env).strip()
            code = ("import importlib.util as u; s = u.spec_from_file_location('d', {!r}); "
                    "m = u.module_from_spec(s); s.loader.exec_module(m); print(m.hermes_home())").format(str(DOCTOR))
            self.assertEqual(core_code(user, code, env=env).strip(), expected)

    def test_jitter_is_stored_as_the_doctor_reads_it(self):
        home = new_home()
        self.addCleanup(shutil.rmtree, home, True)
        create(home, "spread", "hello.py", "local", "--jitter-seconds", "3600", schedule="0 9 * * *")
        [job] = json.loads((home / "cron" / "jobs.json").read_text(encoding="utf-8"))["jobs"]
        module = doctor_module()
        self.assertEqual(module.spread_seconds(job, job["schedule"]["kind"]), 3600, job)
        self.assertIsNone(module.schedule_issue(job["schedule"]), job)

    def test_planned_rerun_is_read_where_the_core_stores_it(self):
        home = new_home()
        self.addCleanup(shutil.rmtree, home, True)
        # An agent job, the only kind that gets one; its next slot is far, or the core waits for that instead.
        core(home, "cron", "create", "every 12h", "Report the news", "--name", "rerun", "--deliver", "local")
        create(home, "once", "hello.py", "local", "--catch-up", "on", schedule="in 1h")
        # The core plans the re-run itself, in the state a failed run leaves: under the lock, after the next slot is known.
        planned = json.loads(core_code(home, "\n".join((
            "import json, importlib.util",
            "from datetime import timedelta",
            "from cron import jobs, unreachable_retry",
            "stored = jobs.load_jobs()",
            "for job in stored:",
            "    if job['name'] == 'rerun':",
            "        assert unreachable_retry.plan_retry(job), 'the core planned no re-run'",
            "    elif importlib.util.find_spec('cron.oneshot_retry'):  # newer than 1.1.2",
            "        from cron import oneshot_retry",
            "        job['schedule']['run_at'] = (jobs._hermes_now() - timedelta(seconds=5)).isoformat()",
            "        assert oneshot_retry.park(job), 'the core planned no re-run'",
            "    else:",
            "        continue",
            "    job.update(last_status='error', last_error='Connection error.')",
            "jobs.save_jobs(stored)",
            "print('PLANNED ' + json.dumps({j['name']: j['next_run_at'] for j in stored if j.get('last_status') == 'error'}))",
        ))).split("PLANNED ", 1)[1])
        self.assertIn("rerun", planned)
        _, data = doctor(home)
        notes = [note for note in data["notes"] if "runs it again by itself" in note]
        self.assertEqual(len(notes), len(planned), data["notes"])
        for name, at in planned.items():
            self.assertTrue(any(f'"{name}"' in note and at in note for note in notes), (name, at, notes))


class LostRun(unittest.TestCase):
    def test_a_run_whose_process_died_is_a_finding(self):
        """One process starts the run and is gone, as in a crash; the next start of the scheduler books it."""
        home = new_home()
        self.addCleanup(shutil.rmtree, home, True)
        job_id = create(home, "lost", "hello.py")
        core(home, "cron", "run", job_id)
        core_code(home, "from cron.jobs import record_ticker_heartbeat; record_ticker_heartbeat(success=True)")
        self.assertEqual(doctor(home)[1]["findings"], [])
        core_code(home, "from cron import executions as e\n"
                        f"e.mark_execution_running(e.create_execution({job_id!r}, source='ticker')['id'])")
        core_code(home, "from cron.executions import recover_interrupted_executions as recover; assert recover() == 1")
        code, data = doctor(home)
        self.assertEqual((code, len(data["findings"])), (1, 1), data["findings"])
        self.assertIn("has no result", data["findings"][0])
        core(home, "cron", "run", job_id)  # the next run that ends settles it
        self.assertEqual(doctor(home)[1]["findings"], [])


class ProfileTheCoreChooses(unittest.TestCase):
    """`hermes profile use` sends bare `hermes` commands to another home. The doctor must read the one they do, or it
    reports a healthy store nobody uses. The core itself shows its choice: a job is saved where it went."""

    def test_doctor_reads_the_home_of_a_bare_hermes(self):
        home = new_home()
        self.addCleanup(shutil.rmtree, home, True)
        homes = {"default": home}
        for name in ("work", "other"):
            homes[name] = home / "profiles" / name
            (homes[name] / "scripts").mkdir(parents=True)
            (homes[name] / "config.yaml").touch()  # makes the folder a profile
            shutil.copy(home / "scripts" / "hello.py", homes[name] / "scripts")
        sticky = home / "active_profile"
        for case, (content, at, marks, expected) in enumerate((
                (b"work\n", home, {}, "work"),
                (b"\xef\xbb\xbfWork\r\n", home, {}, "work"),
                (b"default\n", home, {}, "default"),
                (b"\xff\xfew\x00", home, {}, "default"),
                (b"work\n", homes["other"], {}, "other"),
                (b"work\n", home, {"HERMES_SUPERVISED_CHILD": "1"}, "default"),
                (b"work\n", home, {"HERMES_GATEWAY_PROFILE_PIN": "1"}, "default"))):
            sticky.write_bytes(content)
            name = f"probe-{case}"
            create(at, name, "hello.py", marks=marks)
            saved = [key for key, where in homes.items() if (where / "cron" / "jobs.json").is_file()
                     and name in (where / "cron" / "jobs.json").read_text(encoding="utf-8")]
            _, data = doctor(at, marks=marks)
            self.assertEqual(saved, [expected], (content, at, marks))
            self.assertIn(name, [job["name"] for job in data["jobs"]], (content, at, marks))
            self.assertEqual(data["profile"], expected, (content, at, marks))
        # What a late heartbeat leaves of a deleted profile: a folder with none of the files that make it one.
        (home / "profiles" / "gone" / "cron").mkdir(parents=True)
        sticky.write_bytes(b"gone\n")
        core(home, "cron", "list", ok=(1,))  # the core refuses every command now
        self.assertEqual(doctor(home)[0], 2)


class NamesTheReferenceLists(unittest.TestCase):
    """reference.md against the core, both ways: a name the core dropped sends the agent into an error, and a new one
    the reference lacks is something nobody has looked at yet. Each new core release is checked by the weekly run."""

    @classmethod
    def setUpClass(cls):
        cls.home = new_home()
        skill = DOCTOR.parents[1]
        cls.reference = (skill / "references" / "reference.md").read_text(encoding="utf-8")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.home, ignore_errors=True)

    def section(self, start, end):
        return self.reference.split(start, 1)[1].split(end, 1)[0]

    def test_flags_of_create_and_edit(self):
        """Each command by itself: a flag described for the wrong one ends the command with a usage error."""
        def flags(text):
            return set(re.findall(r"`(--[a-z][a-z-]+)", text))

        intro, table = self.section("`create` flags", "## The `cronjob_manage` tool").split("| Flag | Meaning |", 1)
        documented = {"create": set(), "edit": flags(intro)}
        for name, meaning in re.findall(r"^\| (`--[^|]+(?:\\\|[^|]+)*) \| (.+) \|$", table, re.MULTILINE):
            documented["create"] |= flags(name)
            if "`create` only" not in meaning:
                documented["edit"] |= flags(name)
            for extra in re.findall(r"`edit` (?:also has|has|reverses it with) ((?:`--[a-z-]+`(?:, )?)+)", meaning):
                documented["edit"] |= flags(extra)
        for command, names in documented.items():
            usage = core(self.home, "cron", command, "--help").split("\n\n", 1)[0]
            # The usage line holds every flag; the texts below it name flags of other commands too.
            real = set(re.findall(r"(?<![\w-])(--[a-z]+(?:-[a-z]+)*)(?![\w-])", usage)) - {"--accept-hooks"}
            self.assertEqual((sorted(names - real), sorted(real - names)), ([], []), f"{command}: (gone, not described)")

    def test_subcommands(self):
        documented = set(re.findall(r"^hermes cron ([a-z]+)", self.section("## CLI", "`create` flags"), re.MULTILINE))
        usage = core(self.home, "cron", "--help")
        real = set(re.search(r"\{([a-z,]+)\}", usage).group(1).split(",")) - {"add", "rm", "delete", "history"}  # aliases
        self.assertEqual((sorted(documented - real), sorted(real - documented)), ([], []), "(gone, not described)")

    def test_fields_of_the_tool(self):
        text = self.section("## The `cronjob_manage` tool", "### Consent cards")
        real = set(json.loads(core_code(self.home, "import json\nfrom tools import cronjob_tools\n"
                                                   "from tools.registry import registry\n"
                                                   "schema = registry.get_entry('cronjob_manage').schema\n"
                                                   "print('FIELDS ' + json.dumps(list(schema['parameters']['properties'])))"
                                        ).split("FIELDS ", 1)[1]))
        fields = text.split("Fields for `create`/`update`:", 1)[1].split("Clearing on `update`", 1)[0]
        documented = set(re.findall(r"`([a-z_]+)`", fields)) - {"on", "off", "inherit"}
        self.assertEqual((sorted(documented - real), sorted(real - documented - {"action", "job_id"})), ([], []),
                         "(gone, not described)")

    def test_settings(self):
        rows = re.findall(r"^\| (`[^|]+`) \|", self.section("## `cron:` settings", "Model resolution:"), re.MULTILINE)
        documented = {name.split(".")[0] for row in rows for name in re.findall(r"`([a-z_.]+)`", row)}
        real = set(json.loads(core_code(self.home, "import json\nfrom hermes_cli.config_defaults import DEFAULT_CONFIG\n"
                                                   "print('KEYS ' + json.dumps(list(DEFAULT_CONFIG['cron'])))"
                                        ).split("KEYS ", 1)[1]))
        # Read by cron/unreachable_retry.py without an entry among the defaults.
        self.assertEqual((sorted(documented - real - {"retry_unreachable"}), sorted(real - documented)), ([], []),
                         "(gone, not described)")


class ConsentTheSkillDescribes(unittest.TestCase):
    """What SKILL.md tells the agent about its own `cronjob_manage` calls (Hermes 1.1.0+): which answer means that
    nothing was saved, and which tools a job gets when none were named. Only the person's click is replaced."""

    CREATE = {"action": "create", "name": "Dentist", "schedule": "every day at 9am", "prompt": "Remind about the visit."}

    def setUp(self):
        self.home = new_home()
        self.addCleanup(shutil.rmtree, self.home, True)

    def ask(self, args, answer=None, in_turn=False):
        """The tool's answer to a model's call, the kinds of the cards shown and the jobs saved after it."""
        output = core_code(self.home, "\n".join((
            "import contextlib, json, os",
            f"args, answer, in_turn = json.loads({json.dumps(json.dumps([args, answer, in_turn]))})",
            # Run from a Hermes session, this process would inherit its answer to "is there a person here".
            "for name in ('HERMES_INTERACTIVE', 'HERMES_GATEWAY_SESSION', 'HERMES_EXEC_ASK', 'HERMES_SESSION_PLATFORM'):",
            "    os.environ.pop(name, None)",
            "if answer: os.environ['HERMES_INTERACTIVE'] = '1'",
            "from approval import schedule_card",
            "from cron.jobs import load_jobs",
            "from tools import cronjob_tools, cronjob_turn_proposals",
            "from tools.registry import registry",
            "cards = []",
            "def person(*_, kind=None, **__):",
            "    cards.append(kind)",
            "    return {'approved': answer == 'once', 'outcome': 'approved' if answer == 'once' else 'denied'}",
            "schedule_card._human_decision = person",
            "turn = cronjob_turn_proposals.turn_job_proposals(None) if in_turn else contextlib.nullcontext()",
            "with turn as proposals:",
            "    result = json.loads(registry.dispatch('cronjob_manage', args))",
            "    if in_turn: proposals.result = {'final_response': 'Done.'}  # the turn ended well: now its card comes",
            "print('ANSWER ' + json.dumps([result, cards, load_jobs()]))")))
        return json.loads(output.split("ANSWER ", 1)[1])

    def test_unnamed_toolsets_become_a_read_only_list(self):
        # Nobody can answer a card here, so the job is saved at once.
        result, cards, [saved] = self.ask(self.CREATE)
        self.assertTrue(result["success"], result)
        self.assertEqual(cards, [])
        self.assertTrue(saved["enabled_toolsets_defaulted"], saved)
        self.assertLessEqual(set(saved["enabled_toolsets"]),
                             {"web", "search", "x_search", "vision", "session_search", "no_mcp"})
        self.assertLessEqual({"web", "no_mcp"}, set(saved["enabled_toolsets"]))

    def test_a_declined_card_saves_nothing_even_with_proactive_off(self):
        (self.home / "config.yaml").write_text("cron:\n  proactive: false\n", encoding="utf-8")
        result, cards, saved = self.ask(self.CREATE, answer="deny")
        self.assertEqual((cards, saved), (["schedule"], []), result)
        self.assertTrue(result["declined"], result)

    def test_a_proposed_job_is_saved_only_when_the_person_keeps_it(self):
        for answer, names in (("deny", []), ("once", ["Dentist"])):
            result, cards, saved = self.ask(self.CREATE, answer=answer, in_turn=True)
            self.assertEqual((result["success"], result["proposed"]), (True, True), result)
            self.assertEqual((cards, [job["name"] for job in saved]), (["schedule"], names), answer)

    def test_a_named_list_without_no_mcp_asks_at_once_where_mcp_servers_are_on(self):
        (self.home / "config.yaml").write_text("mcp_servers:\n  demo:\n    command: demo\n", encoding="utf-8")
        for toolsets, proposed in ((["web"], False), (["web", "no_mcp"], True)):
            result, cards, saved = self.ask({**self.CREATE, "enabled_toolsets": toolsets}, answer="deny", in_turn=True)
            self.assertEqual((bool(result.get("proposed")), cards, saved), (proposed, ["schedule"], []), result)

    def test_update_replaces_the_list_of_toolsets(self):
        _, _, [job] = self.ask(self.CREATE)
        _, _, [saved] = self.ask({"action": "update", "job_id": job["id"], "enabled_toolsets": ["terminal"]})
        self.assertEqual(saved["enabled_toolsets"], ["terminal"])
        self.assertNotIn("enabled_toolsets_defaulted", saved)

    def test_changes_and_resume_ask_but_pause_does_not(self):
        job_id = create(self.home, "report", "hello.py")
        _, cards, _ = self.ask({"action": "update", "job_id": job_id, "schedule": "every 2h"}, answer="deny")
        self.assertEqual(cards, ["schedule_edit"])
        _, cards, [saved] = self.ask({"action": "pause", "job_id": job_id}, answer="deny")
        self.assertEqual((cards, saved["state"]), ([], "paused"))
        result, cards, [saved] = self.ask({"action": "resume", "job_id": job_id}, answer="deny")
        self.assertEqual((cards, saved["state"]), (["schedule_edit"], "paused"), result)


class HistoryStillInWal(unittest.TestCase):
    """A long-running gateway keeps executions.db open, so the latest runs live in -wal for a while."""

    def test_latest_run_is_read_from_the_wal(self):
        home = new_home()
        self.addCleanup(shutil.rmtree, home, True)
        job_id = create(home, "report", "hello.py")
        core(home, "cron", "run", job_id)  # creates the database
        database = home / "cron" / "executions.db"
        # A store that is WAL already (made by an SQLite without the WAL-reset bug, as in production): Hermes
        # never switches it back, whatever SQLite it runs on now.
        with sqlite3.connect(database) as connection:
            self.assertEqual(connection.execute("pragma journal_mode=wal").fetchone()[0], "wal")
        connection.close()
        holder = sqlite3.connect(database)  # another open connection: the core's close does not checkpoint
        self.addCleanup(holder.close)
        holder.execute("select count(*) from executions").fetchone()
        core(home, "cron", "run", job_id)
        wal = database.with_name(database.name + "-wal")
        self.assertGreater(wal.stat().st_size if wal.exists() else 0, 0, "the second run is not in -wal")
        self.assertEqual(holder.execute("pragma journal_mode").fetchone()[0], "wal", "Hermes switched WAL off")
        code, data = doctor(home, "--job", job_id)
        self.assertEqual(code, 0, data)
        self.assertEqual((data["history_problems"], data["history_notes"]), ([], []))
        self.assertEqual([run["status"] for run in data["jobs"][0]["runs"]], ["completed", "completed"])


if __name__ == "__main__":
    unittest.main()
