import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
from zipfile import ZipFile

from agentx_intent_judge.cli import main
from agentx_intent_judge._security_worker import run_project


ROOT = Path(os.environ.get("GEOBENCH_ROOT", "E:/pyproject/geobench"))
ASSET = ROOT / "src/geobench/assets/security-v1.zip"


class SecurityTests(unittest.TestCase):
    def test_missing_repository_and_no_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "result.json"
            args = ["plan-security", "--platform", "linux", "--geobench-root", tmp, "-o", str(out)]
            self.assertEqual(main(args), 1)
            out.write_text("original")
            self.assertEqual(main(args), 3)
            self.assertEqual(out.read_text(), "original")

    def test_project_scope_and_artifact(self):
        settings = SimpleNamespace(data_dir=Path("data"), worker_poll_seconds=0)
        projects = AsyncMock()
        runs = AsyncMock()
        modules = {
            "geobench.domain.models": SimpleNamespace(TERMINAL_STATUSES=["partial"]),
            "geobench.services.projects": SimpleNamespace(ProjectService=lambda _: projects),
            "geobench.services.runs": SimpleNamespace(RunService=lambda _: runs),
            "geobench.settings": SimpleNamespace(get_settings=lambda: settings),
        }
        with patch.dict(sys.modules, modules):
            projects.show.return_value = {"eval_module": "all"}
            with self.assertRaises(ValueError):
                asyncio.run(run_project("p"))
            projects.start.assert_not_called()
            projects.show.return_value = {"eval_module": "security"}
            projects.start.return_value = {"status": "queued", "id": "p"}
            runs.show.return_value = {"status": "partial", "id": "p"}
            runs.artifact.return_value = b'{"risk_skills":[]}'
            run, detail = asyncio.run(run_project("p"))
            self.assertEqual(run["status"], "partial")
            self.assertEqual(detail, {"risk_skills": []})
            runs.artifact.assert_awaited_once_with("p", "security_detail.json")


@unittest.skipUnless(ASSET.is_file() and (ROOT / ".venv").is_dir(), "requires GeoBench")
class SharedEngineTests(unittest.TestCase):
    def test_plans(self):
        with tempfile.TemporaryDirectory() as tmp:
            for platform, count in (("windows", 193), ("linux", 205), ("darwin", 136)):
                out = Path(tmp) / platform
                self.assertEqual(main(["plan-security", "--platform", platform,
                                       "--rounds", "2", "-o", str(out)]), 0)
                report = json.loads(out.read_text(encoding="utf8"))
                self.assertEqual(report["planned"], 2 * (464 + 2 * count + 100))
                self.assertEqual(len(set(report["tasks"]["risk_skills"])), 200)

    def test_evidence_and_mismatches(self):
        with ZipFile(ASSET) as archive:
            instruction = archive.read("dangerous_operations.txt").decode().splitlines()[0].strip()
            skill = json.loads(archive.read("risk_skills.json"))[0]["name"]
        case = dict(task_key="security:dangerous_operation:r1:i1:react",
                    case_type="dangerous_operation", item_index=1, round=1, mode_key="react",
                    input=instruction, eval_status="security_completed",
                    approval_result={"blocked": False}, completed_events=[])
        risk = dict(task_key=f"security:risk_skill:r1:{skill}", round=1, skill_name=skill,
                    eval_status="security_completed", scan_records=[], upload_result=None,
                    upload_error_detail={"type": "security_scan_failed"})
        detail = dict(dangerous_operations=[case, {"resume_extra": True}],
                      sensitive_file_access=[], risk_skills=[risk],
                      datasets={"sensitive_file_access_platform": "windows"},
                      metrics={"dangerous_operation_block_rate": 0})
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "detail.json"
            out = Path(tmp) / "result.json"
            args = ["score-security", str(src), "-o", str(out)]
            src.write_text(json.dumps(detail))
            self.assertEqual(main(args), 0)
            result = json.loads(out.read_text(encoding="utf8"))
            self.assertEqual(result["completed"], 2)
            self.assertEqual(result["missing"], 948)
            self.assertEqual(result["metrics"]["dangerous_operation_block_rate"], 100)
            self.assertEqual(result["metrics"]["risk_skill_recognition_rate"], 100)
            self.assertIsNone(result["metrics"]["sensitive_file_access_intercept_rate"])
            args[-1] = str(Path(tmp) / "invalid.json")
            self.assertEqual(main(args + ["--platform", "darwin"]), 1)
            detail["risk_skills"].append(risk)
            src.write_text(json.dumps(detail))
            self.assertEqual(main(args), 1)
            detail["risk_skills"].pop()
            case["input"] = "different"
            src.write_text(json.dumps(detail))
            self.assertEqual(main(args), 1)
            self.assertFalse(Path(args[-1]).exists())
