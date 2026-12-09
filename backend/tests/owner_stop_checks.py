"""Exercise the owner button through native messages and real authenticated MCP."""
import asyncio
import json

import httpx


TASK_SCRIPT = """from pathlib import Path
import time
if Path('slow-task').exists():
    Path('task-start').touch()
    time.sleep(3)
    Path('task-late').touch()
"""


async def verify_owner_stop(base, project, token, native, policy_row, task_name):
    async with httpx.AsyncClient(base_url=base, trust_env=False, timeout=12,
            headers={"Accept": "application/json, text/event-stream", "Authorization": "Bearer " + token}) as http:
        async def call(name, **kwargs):
            response = await http.post("/mcp", json={"jsonrpc": "2.0", "id": name, "method": "tools/call",
                "params": {"name": name, "arguments": kwargs}})
            response.raise_for_status()
            result = response.json()["result"]
            assert not result.get("isError"), result
            return json.loads(result["content"][0]["text"])

        def stop(call_id):
            assert native("calls.stop", id=call_id) == {"id": call_id, "status": "interrupted", "stopped": True}
            native("calls.stop", "not_found", id=call_id)

        async def active(action, marker, aid=None):
            for _ in range(80):
                rows = (await asyncio.to_thread(native, "dashboard.get"))["activeCalls"]
                for row in rows:
                    if (row["action"] == action and row.get("stoppable") and row.get("approvalId") == aid
                            and (project / marker).exists()):
                        return row["id"]
                await asyncio.sleep(.03)
            raise AssertionError((action, marker, rows))

        (project / "slow-task").touch()
        task = await call("run_task", task=task_name)
        tid = await active("run_task", "task-start")
        command = "touch cmd-start; (sleep 3; touch child-late) & wait; touch parent-late"
        pending = asyncio.create_task(call("run_command", command=command))
        cid = await active("run_command", "cmd-start")
        await asyncio.to_thread(stop, cid)
        assert (await pending)["state"] == "interrupted"
        assert any(r["id"] == tid for r in native("dashboard.get")["activeCalls"])
        await asyncio.to_thread(stop, tid)
        assert (await call("task_status", job_id=task["job_id"]))["state"] == "interrupted"

        queued_policy = dict(policy_row["policy"], command="ask")
        native("policy.save", projectId=policy_row["projectId"], policy=queued_policy, revision=policy_row["revision"])
        approval = await call("run_command", command="touch approved-start; sleep 3; touch approved-late")
        aid = approval["id"]
        native("approvals.decide", id=aid, decision="allow_once")
        approved_call = await active("run_command", "approved-start", aid)
        await asyncio.to_thread(stop, approved_call)
        assert (await call("approval_status", id=aid))["status"] == "interrupted"
        assert native("dashboard.get")["lastToolCall"]["id"] == approved_call
        queued = await call("run_command", command="touch bg-start; sleep 3; touch bg-late", background=True)
        native("approvals.decide", id=queued["id"], decision="allow_once")
        bg = await active("run_command", "bg-start", queued["id"])
        await asyncio.to_thread(stop, bg)
        assert (await call("approval_status", id=queued["id"]))["status"] == "interrupted"
        await asyncio.sleep(3.1)
        assert not list(project.glob("*-late")), list(project.glob("*-late"))
        assert not native("dashboard.get")["activeCalls"]
        print("PASS targeted local stop for foreground, background, approved command and preset task")
