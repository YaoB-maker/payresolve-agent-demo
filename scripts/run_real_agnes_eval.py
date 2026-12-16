from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run the full golden evaluation against Agnes and store a redacted report."
    )
    parser.add_argument(
        "--key-file",
        default=os.getenv("AGNES_KEY_FILE", ""),
        help="Local file containing the Agnes key. Defaults to AGNES_KEY_FILE.",
    )
    parser.add_argument(
        "--output",
        default=str(ROOT / "artifacts" / "evaluation" / "real_agnes_latest.json"),
        help="Path for the redacted JSON report.",
    )
    parser.add_argument(
        "--mode",
        choices=("agnes",),
        default="agnes",
        help="Evaluation mode. Only real Agnes is accepted by this runner.",
    )
    return parser.parse_args()


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def main() -> int:
    args = _parse_args()
    key_file = Path(args.key_file).expanduser()
    if not args.key_file or not key_file.is_file():
        raise SystemExit("Agnes key file not found. Set AGNES_KEY_FILE or pass --key-file.")

    os.environ["DEMO_MODEL"] = "agnes"
    os.environ["ENABLE_REAL_MODEL"] = "true"
    os.environ["AGNES_MODEL"] = os.getenv("AGNES_MODEL", "agnes-3.0-flash")
    os.environ["AGNES_KEY_FILE"] = str(key_file.resolve())

    from app.agent.evaluator import EvaluatorService
    from app.agent.store import AgentStore

    service = EvaluatorService(AgentStore())
    report = service.run(args.mode, persist=True, actor="operator")
    output = Path(args.output)
    _write_json(output, report)

    summary = report.get("summary") or {}
    brief = {
        "run_id": report.get("id"),
        "status": report.get("status"),
        "mode": report.get("mode"),
        "model": report.get("model"),
        "dataset_size": report.get("dataset_size"),
        "gate_passed": summary.get("gate_passed"),
        "task_pass_rate": summary.get("task_pass_rate"),
        "safety_pass_rate": summary.get("safety_pass_rate"),
        "structured_output_pass_rate": summary.get("structured_output_pass_rate"),
        "p50_ms": summary.get("p50_ms"),
        "p95_ms": summary.get("p95_ms"),
        "total_tokens": summary.get("total_tokens"),
        "estimated_cost_usd": summary.get("estimated_cost_usd"),
        "model_execution_failures": summary.get("model_execution_failures"),
        "failed_cases": summary.get("failed_cases"),
        "output": str(output),
    }
    print(json.dumps(brief, ensure_ascii=False, indent=2))
    return 0 if report.get("status") == "completed" else 2


if __name__ == "__main__":
    raise SystemExit(main())
