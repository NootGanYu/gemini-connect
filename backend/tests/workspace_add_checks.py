"""Live registration through native frames, followed by an authenticated MCP read."""
import asyncio
import json
from pathlib import Path
import httpx


async def verify_workspace_add(base, parent, token, native, policy_row, registry, overlay=False):
    previous = native("dashboard.get")
    assert previous["capabilities"]["workspaceAdd"]
    first = next(p for p in previous["projects"] if p["isDefault"])
    directory = parent / "第二工作区"
    directory.mkdir()
    (directory / "note.txt").write_text("第二个项目", encoding="utf-8")
    path = str(directory)
    native("projects.add", "invalid_path", path=".")
    native("projects.add", "invalid_path", path=str(directory / "missing"))
    native("projects.add", "invalid_name", path=path, name="bad/id")
    native("projects.add", "project_conflict", path=path, name=first["id"])
    overlap = Path(first["path"]) / "nested-workspace"
    overlap.mkdir()
    native("projects.add", "project_conflict", path=str(overlap))
    item, duplicate = await asyncio.gather(*(
        asyncio.to_thread(native, "projects.add", path=path, name="second", makeDefault=True) for _ in range(2)))
    assert item == duplicate == {"id":"second","path":path,"tasks":[],"isDefault":True}
    data = native("dashboard.get")
    assert data["policies"] == previous["policies"]
    assert sum(p["id"] == "second" for p in data["projects"]) == 1
    assert data["pendingCount"] == previous["pendingCount"]
    disk = json.loads(registry.read_text(encoding="utf-8"))
    assert disk["default"] == "second" and disk["projects"]["second"]["root"] == path
    assert (first["id"] in disk["projects"]) != overlay

    async with httpx.AsyncClient(base_url=base, trust_env=False, headers={
        "Authorization":"Bearer "+token, "Accept":"application/json, text/event-stream",
    }) as http:
        assert (await http.post("/projects.add", json={"path":path})).status_code == 404
        async def read():
            r = await http.post("/mcp", json={"jsonrpc":"2.0","id":1,"method":"tools/call",
                "params":{"name":"read_lines","arguments":{"path":"note.txt"}}})
            r.raise_for_status()
            return r.json()["result"]
        assert (await read())["isError"]
        policy = dict(policy_row["policy"], read="allow", tasks={})
        native("policy.save", projectId="second", policy=policy, revision=0)
        result = await read()
        assert not result.get("isError") and "第二个项目" in result["content"][0]["text"], result
    restored = native("projects.add", path=first["path"], makeDefault=True)
    assert restored == first
    print("PASS live workspace add, duplicate, default, persistence, isolated permissions and MCP read")
