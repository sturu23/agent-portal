from pathlib import Path

from sqlalchemy import select

from app.db.models import Event


async def test_create_project_detects_branch_and_slug(client, git_repo: Path):
    r = await client.post("/api/projects", json={"name": "My Startup!", "repo_path": str(git_repo)})
    assert r.status_code == 201, r.text
    p = r.json()
    assert p["slug"] == "my-startup"
    assert p["default_branch"] == "main"
    assert Path(p["repo_path"]) == git_repo.resolve()
    assert p["status"] == "active"


async def test_slug_is_made_unique(client, git_repo: Path):
    for _ in range(2):
        r = await client.post("/api/projects", json={"name": "Dup", "repo_path": str(git_repo)})
        assert r.status_code == 201
    slugs = sorted(p["slug"] for p in (await client.get("/api/projects")).json())
    assert slugs == ["dup", "dup-2"]


async def test_explicit_slug_conflict(client, git_repo: Path):
    body = {"name": "A", "slug": "a", "repo_path": str(git_repo)}
    assert (await client.post("/api/projects", json=body)).status_code == 201
    assert (await client.post("/api/projects", json=body)).status_code == 409


async def test_repo_path_must_exist(client, tmp_path: Path):
    r = await client.post("/api/projects", json={"name": "x", "repo_path": str(tmp_path / "nope")})
    assert r.status_code == 422
    assert "does not exist" in r.json()["detail"]


async def test_repo_path_must_be_git_repo(client, tmp_path: Path):
    r = await client.post("/api/projects", json={"name": "x", "repo_path": str(tmp_path)})
    assert r.status_code == 422
    assert "not a git repository" in r.json()["detail"]


async def test_repo_path_must_be_repo_root(client, git_repo: Path):
    sub = git_repo / "sub"
    sub.mkdir()
    r = await client.post("/api/projects", json={"name": "x", "repo_path": str(sub)})
    assert r.status_code == 422
    assert "root" in r.json()["detail"]


async def test_repo_path_must_be_absolute(client):
    r = await client.post("/api/projects", json={"name": "x", "repo_path": "relative/path"})
    assert r.status_code == 422


async def test_branch_must_exist(client, git_repo: Path):
    r = await client.post(
        "/api/projects",
        json={"name": "x", "repo_path": str(git_repo), "default_branch": "develop"},
    )
    assert r.status_code == 422
    assert "develop" in r.json()["detail"]


async def test_update_get_delete_with_events(client, session, git_repo: Path):
    pid = (
        await client.post("/api/projects", json={"name": "P", "repo_path": str(git_repo)})
    ).json()["id"]
    r = await client.patch(f"/api/projects/{pid}", json={"goals": "Ship v1", "status": "paused"})
    assert r.status_code == 200
    assert r.json()["goals"] == "Ship v1"
    assert r.json()["status"] == "paused"

    # explicit null on non-nullable fields is ignored
    r = await client.patch(f"/api/projects/{pid}", json={"name": None})
    assert r.json()["name"] == "P"

    assert (await client.get(f"/api/projects/{pid}")).status_code == 200
    assert (await client.delete(f"/api/projects/{pid}")).status_code == 204
    assert (await client.get(f"/api/projects/{pid}")).status_code == 404

    types = (await session.scalars(select(Event.type).order_by(Event.id))).all()
    assert types == ["project.created", "project.updated", "project.deleted"]


async def test_patch_without_changes_emits_no_event(client, session, git_repo: Path):
    pid = (
        await client.post("/api/projects", json={"name": "P", "repo_path": str(git_repo)})
    ).json()["id"]
    await client.patch(f"/api/projects/{pid}", json={"name": "P"})
    types = (await session.scalars(select(Event.type))).all()
    assert types == ["project.created"]


async def test_unknown_project_404(client):
    assert (await client.get("/api/projects/999")).status_code == 404
    assert (await client.patch("/api/projects/999", json={"goals": "x"})).status_code == 404
    assert (await client.delete("/api/projects/999")).status_code == 404
