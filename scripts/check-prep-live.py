"""S03c live harness: ONE planning call, inside an explicit cap, with the ledger summary printed.

This is the only way to spend money in the preparation flow, and it never runs on its own:
- `--cap-cny` is the user's own cap (default 0.2 CNY, hard ceiling 2.0);
- the run authorizes exactly one id, runs the preparation Worker with `--provider live`, and
  prints the plan plus the ledger rows for that authorization;
- it refuses to run when the key is missing, when live is not enabled in model.json, or when the
  authorization already has any call that is not KNOWN (UNKNOWN means "stop and ask a human").

usage:
  python scripts/check-prep-live.py --config .private/postgres/test.json --cap-cny 0.2
"""
import argparse
import asyncio
import json
import subprocess
import sys
from datetime import date
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend" / "src"))
sys.path.insert(0, str(ROOT / "backend" / "tests"))

from interview_agent.api.__main__ import selector_loop  # noqa: E402
from interview_agent.billing.config import default_policy  # noqa: E402
from interview_agent.billing.ledger import authorize  # noqa: E402
from interview_agent.interviews.billing import InterviewLedger, InterviewPolicy  # noqa: E402
from interview_agent.storage.config import DatabaseSettings, Settings  # noqa: E402


async def _clear_queue(worker_config: Path):
    from interview_agent.worker.config import WorkerSettings
    settings = WorkerSettings.load(worker_config)
    redis = settings.redis.connect()
    try:
        await redis.delete(settings.stream + ':preparations')
    finally:
        await redis.aclose()


def preflight(model_config: Path):
    value = json.loads(model_config.read_text(encoding="utf-8")) if model_config.is_file() else {}
    if not value.get("prep_enabled"):
        raise SystemExit("prep_enabled is not true in model.json: refusing to spend")


# One synthetic answer per stage type: a fixed weak technical answer is never reused
# across a technical, a business and an HR round.
DEFAULT_ANSWERS = {
    'technical': '不知道，只加volatile。',
    'business_judgement': '我会先小流量上线并保留人工确认，用退款成功率和误退率决定是否扩大。',
    'hr': '我每周可以到岗四天，动机是想做 Agent 工程；之前在社团负责过跨组协调。',
}
STAGE_KIND = {'tech-1': 'technical', 'tech-2': 'technical', 'tech-3': 'business_judgement',
              'hr': 'hr'}


ROLE_DIRECTION = {"java-backend": "Java后端", "ai-application": "AI应用开发"}


def job_context(role):
    """The goal message and direction that match the configured role (Java stays the default)."""
    direction = ROLE_DIRECTION.get(role, "Java后端")
    return f"准备{direction}面试", direction


def answer_for(stage_key, explicit):
    """The synthetic answer used for a stage, matched to its stage type."""
    if explicit:
        return explicit
    return DEFAULT_ANSWERS[STAGE_KIND.get(stage_key, 'technical')]
    return value


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True, help="API config the prep Worker should use")
    parser.add_argument("--model-config", type=Path, default=ROOT / "settings/model.json")
    parser.add_argument("--policy", type=Path, default=ROOT / "configs/ja05-deepseek-flash.json")
    parser.add_argument("--cap-cny", type=float, default=0.2)
    parser.add_argument("--authorization", default=None)
    parser.add_argument("--credentials", default="vault", help="'vault' or a key file path")
    parser.add_argument("--stage", default=None,
                        help="optional stage key (e.g. tech-2): creates a process and prepares that stage")
    parser.add_argument("--business-source", action="store_true",
                        help="seed one synthetic department source for this account before preparing (arm B)")
    parser.add_argument("--through-interview", action="store_true",
                        help="after the plan: confirm, open the session, take one question and one answer (live)")
    parser.add_argument("--answer", default=None,
                        help="explicit synthetic answer; by default one matched to the stage type")
    parser.add_argument("--role", default="java-backend",
                        help="training role for every preparation (e.g. ai-application)")
    parser.add_argument("--history-policy", choices=["continuous", "independent"],
                        default="continuous", help="multi-stage handoff policy for the process")
    parser.add_argument("--second-stage", action="store_true",
                        help="with --through-interview: also prepare the next stage and record its first question")
    parser.add_argument("--second-stage-key", default="tech-2",
                        help="stage used by --second-stage (tech-2, tech-3 or hr)")
    parser.add_argument("--jd-file", type=Path, default=None,
                        help="read this archived JD text into the goal creation")
    parser.add_argument("--planner-provider", choices=["live", "scripted"], default="live",
                        help="scripted keeps the deterministic plan (same first question) while the interview stays live")
    parser.add_argument("--profile", choices=["quick", "full"], default=None,
                        help="preparation profile; full is what projects JD coverage")
    parser.add_argument("--out", type=Path, default=None,
                        help="write the result JSON here (worker logs on stderr cannot pollute it)")
    args = parser.parse_args()
    if not 0.2 <= args.cap_cny <= 2.0:
        raise SystemExit("cap must be between 0.2 and 2.0 CNY")
    preflight(args.model_config)

    settings = Settings.load(args.config)
    owner = DatabaseSettings.model_validate_json(
        (args.config.parent / "test-migration.json").read_text(encoding="utf-8"))
    policy = InterviewPolicy.load(args.policy)
    identity = args.authorization or f"desktop-prep-{date.today():%Y%m%d}-cny{args.cap_cny:g}"
    asyncio.run(authorize(owner, policy, identity, int(round(args.cap_cny * 1_000_000_000))),
                loop_factory=selector_loop)

    # The preparation itself is created through the real API so ownership/idempotency apply.
    from test_postgres import client_for, signup
    with client_for(settings) as client:
        client.headers["Origin"] = settings.origin
        account = signup(client)
        uid = account["user"]["id"]
        if args.business_source:
            # Arm B input: one synthetic department source, stored through the product's own save().
            from interview_agent.question_banks.public_sources import save

            async def seed():
                from psycopg import AsyncConnection
                source = {
                    "url": "https://example.invalid/department-notes",
                    "title": "智能客服部门说明（合成）",
                    "excerpt": "客服团队负责退款与工单处理，Agent 工具链由平台组维护。",
                    "target_quote": "Java 并发与事务",
                    "id": "synthetic-department-1",
                    "content_sha256": "c" * 64,
                    "fetched_at": "2026-12-12T00:00:00+00:00",
                    "department": "智能客服部",
                }
                async with await AsyncConnection.connect(settings.database.conninfo()) as conn:
                    async with conn.transaction():
                        await save(conn, uid, args.role, [source])

            asyncio.run(seed(), loop_factory=selector_loop)
        job_text = args.jd_file.read_text(encoding="utf-8") if args.jd_file else None
        goal = client.post("/api/career-goals/",
                           json={"message": f"准备{job_context(args.role)[1]}面试，无简历也可以。",
                                 "conditions": {"direction": job_context(args.role)[1]},
                                 **({"jd_text": job_text} if job_text else {})},
                           headers={"Idempotency-Key": uuid4().hex}).json()
        stage_body = {}
        if args.stage:
            process = client.post(f"/api/career-goals/{goal['id']}/interview-processes",
                                  json={"expected_version": goal["version"],
                                        "history_policy": args.history_policy,
                                        **({"include_hr": True}
                                           if args.second_stage_key == "hr" else {})},
                                  headers={"Idempotency-Key": uuid4().hex}).json()
            stage = next(item for item in process["stages"] if item["stage_key"] == args.stage)
            stage_body = {"process_id": process["id"], "stage_id": stage["id"]}
        prep = client.post(f"/api/career-goals/{goal['id']}/interview-preparations",
                           json={"expected_version": 1, "role": args.role, "max_questions": 2,
                                 **({"profile": args.profile} if args.profile else {}),
                                 **stage_body},
                           headers={"Idempotency-Key": uuid4().hex}).json()

        worker_config = args.config.parent.parent / "redis" / "test-worker.json"
        # This harness owns the preparation queue for its run: leftover notifications from earlier
        # one-off runs would otherwise be consumed first and the run would look like it did nothing.
        asyncio.run(_clear_queue(worker_config), loop_factory=selector_loop)
        # `--once` consumes one notification; a real deployment loops, so this harness does too.
        # It stops as soon as this preparation leaves PENDING, so a backlog cannot look like a
        # failure, and it never retries a preparation that already failed (that costs money).
        runs = []
        plan = prep
        for _ in range(8):
            if plan["status"] != "PENDING":
                break
            result = subprocess.run([sys.executable, "-X", "utf8", "-m", "interview_agent.interview_prep.worker",
                                     "--config", str(worker_config), "--provider", args.planner_provider,
                                     "--authorization", identity, "--credentials", args.credentials,
                                     "--policy", str(args.policy), "--once"],
                                    cwd=ROOT, capture_output=True, text=True,
                                    env={**__import__("os").environ, "PYTHONPATH": str(ROOT / "backend/src")})
            runs.append({"phase": "plan", "provider": args.planner_provider, "exit": result.returncode,
                         "stderr": (result.stderr or "").strip().splitlines()[-4:]})
            plan = client.get(f"/api/career-goals/{goal['id']}/interview-preparations/{prep['id']}").json()

        extra = {}
        if args.through_interview and plan["status"] == "WAITING_FOR_USER":
            # Continue the same preparation into a live interview: confirm, open, one question,
            # one synthetic answer, the next question. Every step is a real worker run.
            environment = {**__import__("os").environ,
                           "PYTHONPATH": str(ROOT / "backend/src")}

            def worker_once(module):
                # The preparation may run with the deterministic plan while the interview
                # stays live: that keeps the first question identical across the arms.
                provider = (args.planner_provider
                            if module.endswith('interview_prep.worker') else 'live')
                return subprocess.run(
                    [sys.executable, "-X", "utf8", "-m", module,
                     "--config", str(worker_config), "--provider", provider,
                     "--authorization", identity, "--credentials", args.credentials,
                     "--policy", str(args.policy), "--once"],
                    cwd=ROOT, capture_output=True, text=True, env=environment).returncode

            def prep_state():
                return client.get(f"/api/career-goals/{goal['id']}/interview-preparations/{prep['id']}").json()

            confirmed = client.post(
                f"/api/career-goals/{goal['id']}/interview-preparations/{prep['id']}/confirm",
                json={"expected_version": plan["version"], "plan_sha256": plan["plan_sha256"],
                      "decision": "approve"},
                headers={"Idempotency-Key": uuid4().hex}).json()
            for _ in range(6):
                if confirmed.get("session_id"):
                    break
                runs.append({"phase": "open", "exit": worker_once("interview_agent.interview_prep.worker")})
                confirmed = prep_state()
            session_id = confirmed.get("session_id")
            extra["interview"] = {"session_id": session_id}
            if session_id:
                runs.append({"phase": "first_question",
                             "exit": worker_once("interview_agent.interviews.worker")})
                opened = client.get(f"/api/career-goals/{goal['id']}/interviews/{session_id}").json()
                questions = [event for event in opened["events"] if event["kind"] == "question"]
                extra["interview"]["first_question"] = (
                    {key: questions[-1]["payload"].get(key) for key in ("topic_id", "question_id", "text")}
                    if questions else None)
                if questions:
                    client.post(
                        f"/api/career-goals/{goal['id']}/interviews/{session_id}/answers",
                        json={"expected_version": opened["version"],
                              "question_id": questions[-1]["id"],
                              "text": answer_for(args.stage, args.answer)},
                        headers={"Idempotency-Key": uuid4().hex})
                    runs.append({"phase": "answer",
                                 "exit": worker_once("interview_agent.interviews.worker")})
                    after = client.get(f"/api/career-goals/{goal['id']}/interviews/{session_id}").json()
                    questions2 = [event for event in after["events"] if event["kind"] == "question"]
                    extra["interview"]["second_question"] = (
                        {key: questions2[-1]["payload"].get(key) for key in ("topic_id", "question_id", "text")}
                        if len(questions2) > len(questions) else None)
                    extra["interview"]["status"] = after["status"]
                    client.post(
                        f"/api/career-goals/{goal['id']}/interviews/{session_id}/stop",
                        json={"expected_version": after["version"]},
                        headers={"Idempotency-Key": uuid4().hex})
            if args.second_stage and extra.get("interview", {}).get("session_id"):
                # Counterfactual: 二面 opened after the same 一面 answer, with or without the
                # handoff. Only the process history policy differs between the two runs.
                tech2 = next(item for item in process["stages"]
                             if item["stage_key"] == args.second_stage_key)
                version = client.get(f"/api/career-goals/{goal['id']}").json()["version"]
                prep2 = client.post(
                    f"/api/career-goals/{goal['id']}/interview-preparations",
                    json={"expected_version": version, "role": args.role, "max_questions": 2,
                          **({"profile": args.profile} if args.profile else {}),
                          "process_id": process["id"], "stage_id": tech2["id"]},
                    headers={"Idempotency-Key": uuid4().hex}).json()
                for _ in range(8):
                    if prep2["status"] != "PENDING":
                        break
                    runs.append({"phase": "stage2_plan",
                                 "exit": worker_once("interview_agent.interview_prep.worker")})
                    prep2 = client.get(
                        f"/api/career-goals/{goal['id']}/interview-preparations/{prep2['id']}").json()
                extra["stage2"] = {"prep_status": prep2["status"], "error": prep2.get("error_code"),
                                   "history_policy": args.history_policy,
                                   "plan_handoff": (prep2.get("plan") or {}).get("stage_handoff")}
                if prep2["status"] == "WAITING_FOR_USER":
                    confirmed2 = client.post(
                        f"/api/career-goals/{goal['id']}/interview-preparations/{prep2['id']}/confirm",
                        json={"expected_version": prep2["version"],
                              "plan_sha256": prep2["plan_sha256"], "decision": "approve"},
                        headers={"Idempotency-Key": uuid4().hex}).json()
                    for _ in range(6):
                        if confirmed2.get("session_id"):
                            break
                        runs.append({"phase": "stage2_open",
                                     "exit": worker_once("interview_agent.interview_prep.worker")})
                        confirmed2 = client.get(
                            f"/api/career-goals/{goal['id']}/interview-preparations/{prep2['id']}").json()
                    session2 = confirmed2.get("session_id")
                    extra["stage2"]["session_id"] = session2
                    if session2:
                        runs.append({"phase": "stage2_first_question",
                                     "exit": worker_once("interview_agent.interviews.worker")})
                        opened2 = client.get(
                            f"/api/career-goals/{goal['id']}/interviews/{session2}").json()
                        questions2 = [event for event in opened2["events"] if event["kind"] == "question"]
                        extra["stage2"]["first_question"] = (
                            {key: questions2[-1]["payload"].get(key)
                             for key in ("topic_id", "question_id", "text")}
                            if questions2 else None)
                        latest2 = opened2
                        if questions2:
                            # Same first question, same synthetic answer in both arms: only
                            # then can a different next question be attributed to the handoff.
                            client.post(
                                f"/api/career-goals/{goal['id']}/interviews/{session2}/answers",
                                json={"expected_version": opened2["version"],
                                      "question_id": questions2[-1]["id"],
                                  "text": answer_for(args.second_stage_key, args.answer)},
                                headers={"Idempotency-Key": uuid4().hex})
                            runs.append({"phase": "stage2_answer",
                                         "exit": worker_once("interview_agent.interviews.worker")})
                            after2 = client.get(
                                f"/api/career-goals/{goal['id']}/interviews/{session2}").json()
                            latest2 = after2
                            questions3 = [event for event in after2["events"]
                                          if event["kind"] == "question"]
                            extra["stage2"]["second_question"] = (
                                {key: questions3[-1]["payload"].get(key)
                                 for key in ("topic_id", "question_id", "text")}
                                if len(questions3) > len(questions2) else None)
                        client.post(
                            f"/api/career-goals/{goal['id']}/interviews/{session2}/stop",
                            json={"expected_version": latest2["version"]},
                            headers={"Idempotency-Key": uuid4().hex})

    async def ledger():
        from psycopg.rows import dict_row
        from psycopg_pool import AsyncConnectionPool
        pool = AsyncConnectionPool(settings.database.conninfo(), open=False, kwargs={"row_factory": dict_row})
        try:
            await pool.open(wait=True)
            return await InterviewLedger(pool, policy, identity).summary()
        finally:
            await pool.close()

    summary = asyncio.run(ledger(), loop_factory=selector_loop)
    result = {"authorization": identity, "prep_id": prep["id"], "status": plan["status"],
              "plan": plan.get("plan"), "error_code": plan.get("error_code"),
              "worker_runs": runs, **extra,
              "ledger": {"state": summary["authorization_state"], "attempts": summary["http_attempts"],
                         "usage_status": summary["usage_status"],
                         "accounted_upper_nano": summary["accounted_upper_nano"]}}
    if args.out:
        args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2, default=str),
                            encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    main()
