"""Task diagnostics use just the bundled version and permission calls."""
import ctypes as C
import io
import json
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import Mock, patch

from test_desktop_task import Fake, d
with patch.object(sys, "path", [str(Path(d.__file__).parent), *sys.path]):
    import desktop_runtime as runtime
    import check_desktop


class Runtime(unittest.TestCase):
    def setUp(self):
        self.backend = Fake()
        self.api = self.backend.native = d.nc.NativeControls()
        self.api.handle = 101
        self.api.owner = threading.current_thread()
        self.api._home = d.os.getenv("AGENT_DESKTOP_HOME")
        self.api._lib = Mock(spec=["ad_version","ad_check_permissions","ad_last_error_delivery_semantics"])
        self.api._lib.ad_last_error_delivery_semantics.return_value = -1
        self.api._lib.ad_check_permissions.return_value = 0
        self.api._free = Mock()
        self.env = dict(command="version", ok=True, version="2.7",
                        data=dict(version="1.4.1", target="x86_64", os="windows"))
        self.raw = None
        self.rc = 0
        self.empty = False

        def emit(out):
            if not self.empty:
                self.storage=C.create_string_buffer(
                    self.raw if self.raw is not None else json.dumps(self.env).encode())
                out._obj.value=C.addressof(self.storage)
            return self.rc

        self.api._lib.ad_version.side_effect=emit
        self.t=self.enterContext(d.DesktopTask(backend=self.backend))
        self.monitors=self.enterContext(patch.object(runtime, "_monitors", return_value=1))

    def tearDown(self):
        self.assertFalse(self.backend.observations or self.backend.log)

    def test_read_only_diagnostics_share_adapter(self):
        version=self.t.version()
        self.assertEqual((version["os"],version["target"],version["version"],version["protocol"],version["abi"]),
                         ("windows","x86_64","1.4.1","2.7",7))
        self.assertEqual(self.t.permissions()["accessibility"],"granted")
        row=self.t.status()
        self.assertFalse(row["task"]["writable"])
        self.assertEqual(row["runtime"],version)
        self.assertEqual((self.backend.opened,self.api._free.call_count),(1,2))
        self.assertEqual(self.api._lib.ad_check_permissions.call_args.args,(101,))

    def test_no_session_or_original_payload(self):
        self.t._last_receipt={"secret":"private document"}
        self.env["data"]["private"]="private document"
        self.t._observations[9]="private document"
        self.assertNotIn("private document",json.dumps(self.t.status()))
        self.assertEqual(self.t._observations[9],"private document")
        self.assertEqual(self.t._last_receipt,{"secret":"private document"})

    def test_report_delivery_barriers_without_clearing(self):
        self.t.paused=self.t._unconfirmed_dispatch=True
        self.t._pending_recovery={"private":"never print"}
        self.t.counts["save_pending"]=2
        out=self.t.status()
        self.assertEqual(out["task"],dict(writable=False,paused=True,unknown_delivery=True,
                                         checkpoint_pending=True, save_pending=2))
        self.assertNotIn("never print",json.dumps(out))
        self.assertTrue(self.t.paused and self.t._unconfirmed_dispatch)
        self.assertEqual(self.t.counts["save_pending"],2)
        self.assertIsNone(out["action_permitted"])

    def test_denial_and_unavailable_are_distinct(self):
        for rc, status in ((-1,"denied"),(-12,"unknown"),(0,"granted")):
            self.api._lib.ad_check_permissions.return_value=rc
            p=self.t.permissions()
            self.assertEqual(p["accessibility"],status)
            self.assertEqual(p["target_access"],"not_checked")
            self.assertFalse(p["request_sent"] or p["interaction_authorized"])
        self.api._lib.ad_version.assert_not_called()

    def test_missing_monitor_does_not_mean_permission(self):
        self.monitors.return_value=0
        self.assertEqual(self.t.permissions()["screen_recording"],"unknown")

    def test_error_code_cannot_be_shadowed_by_permission_probe_name(self):
        for rc, code in ((-5,"unsupported"),(-6,"window_changed"),(-9,"timeout"),(-14,"policy_denied"),
                         (-15,"ambiguous"),(-16,"unavailable"),(-999,"unavailable")):
            for query in (self.t.permissions,self.t.status):
                with self.subTest(rc=rc,query=query.__name__):
                    self.api._lib.ad_check_permissions.return_value=rc
                    with self.assertRaises(d.TaskError) as err:
                        query()
                    self.assertEqual(err.exception.code,code)
                    self.assertEqual(err.exception.info["delivery"],"not_sent")
        self.assertFalse(self.t.write or self.t.paused)

    def test_uncertain_disposition_still_precedes_symbol(self):
        error=d.nc.NativeFailure("check_permissions",-9,self.api._lib)
        self.assertIn("check_permissions",str(error))
        error.disposition=(3,0)
        self.assertEqual(d._native_error(error),"unknown")

    def test_timeout_not_granted(self):
        self.api._lib.ad_check_permissions.return_value=-9
        with self.assertRaises(d.TaskError) as e:
            self.t.permissions()
        self.assertEqual(e.exception.code,"timeout")
        self.monitors.assert_not_called()

    def test_failed_envelope_released_once(self):
        self.rc=-9
        with self.assertRaises(d.TaskError):
            self.t.version()
        self.api._free.assert_called_once()
        self.assertEqual(self.api._free.call_args.args[0].value,C.addressof(self.storage))

    def test_null_not_freed(self):
        self.empty=True
        with self.assertRaises(d.TaskError):
            self.t.version()
        self.api._free.assert_not_called()

    def test_malformed_json_freed_without_raw_error(self):
        self.raw=b"private document"
        with self.assertRaises(d.TaskError) as caught:
            self.t.version()
        self.api._free.assert_called_once()
        self.assertNotIn("private",str(caught.exception.info))

    def test_version_protocol_command_and_arch(self):
        for item in (dict(data={}),dict(data=dict(self.env["data"],os="linux")),
                     dict(data=dict(self.env["data"],target="aarch64")),dict(command="status"),
                     dict(version="2.8"),dict(ok=1),dict(error={"code":-1})):
            with self.subTest(item=item), patch.dict(self.env,item), self.assertRaises(d.TaskError):
                self.t.version()
        self.assertEqual(self.api._free.call_count,7)

    def test_closed_task(self):
        self.t.open=False
        with self.assertRaises(d.TaskError):
            self.t.status()
        self.api._lib.ad_version.assert_not_called()

    def test_policy_never_requests_access(self):
        with patch.dict(d.os.environ,AGENT_DESKTOP_TRACE="1"), self.assertRaises(d.TaskError):
            self.t.permissions()
        self.api._lib.ad_check_permissions.assert_not_called()

    def test_changed_adapter_rejected(self):
        self.api._window_digest=None
        with self.assertRaises(d.TaskError):
            self.t.version()
        self.api._lib.ad_version.assert_not_called()

    def test_cli_mutual_exclusion_and_no_requests(self):
        with patch.object(d,"DesktopTask") as make, patch.object(sys,"stderr",io.StringIO()):
            for args in (["--status","--list-apps"],["--permissions","--request"],
                         ["--status","--titles"],["--version","--app","other.exe"]):
                with self.assertRaises(SystemExit) as e:
                    check_desktop.main(args)
                self.assertEqual(e.exception.code,2)
            make.assert_not_called()

    def test_cli_reports_denied_without_acting(self):
        self.api._lib.ad_check_permissions.return_value=-1
        with patch.object(d,"DesktopTask") as enter, patch.object(sys,"stdout",io.StringIO()) as out:
            enter.return_value.__enter__.return_value=self.t
            self.assertEqual(check_desktop.main(["--permissions"]),0)
        row=json.loads(out.getvalue())
        self.assertEqual(row["data"]["accessibility"],"denied")
        self.assertEqual(row["delivery"],"not_sent")
        self.assertFalse(row["input"])
