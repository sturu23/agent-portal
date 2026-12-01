from pathlib import Path

import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError

from app.db.models import Event, Project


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


async def test_soft_delete_keeps_project_id_on_all_events(client, session, git_repo: Path):
    pid = (
        await client.post("/api/projects", json={"name": "Hist", "repo_path": str(git_repo)})
    ).json()["id"]
    await client.patch(f"/api/projects/{pid}", json={"goals": "g"})
    assert (await client.delete(f"/api/projects/{pid}")).status_code == 204

    # Hidden from the API...
    assert (await client.get(f"/api/projects/{pid}")).status_code == 404
    assert (await client.patch(f"/api/projects/{pid}", json={"goals": "x"})).status_code == 404
    assert (await client.delete(f"/api/projects/{pid}")).status_code == 404
    assert pid not in [p["id"] for p in (await client.get("/api/projects")).json()]

    # ...but the row is kept, marked deleted, and every event still points at it.
    session.expire_all()
    project = await session.get(Project, pid)
    assert project is not None and project.deleted_at is not None
    rows = (await session.execute(select(Event.type, Event.project_id).order_by(Event.id))).all()
    assert [tuple(r) for r in rows] == [
        ("project.created", pid),
        ("project.updated", pid),
        ("project.deleted", pid),
    ]
    api_events = (await client.get("/api/events")).json()
    assert {e["project_id"] for e in api_events} == {pid}


async def test_deleted_project_slug_is_not_reused(client, git_repo: Path):
    body = {"name": "Same", "repo_path": str(git_repo)}
    pid = (await client.post("/api/projects", json=body)).json()["id"]
    await client.delete(f"/api/projects/{pid}")
    r = await client.post("/api/projects", json=body)
    assert r.status_code == 201
    assert r.json()["slug"] == "same-2"


async def test_hard_delete_of_project_with_events_is_blocked(client, session, git_repo: Path):
    pid = (
        await client.post("/api/projects", json={"name": "P", "repo_path": str(git_repo)})
    ).json()["id"]
    with pytest.raises(IntegrityError):
        await session.execute(delete(Project).where(Project.id == pid))
    await session.rollback()
    assert await session.scalar(select(func.count()).select_from(Event)) == 1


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


# --- "Create new repo" ---------------------------------------------------------------


def _git_out(repo: Path, *args: str) -> str:
    import subprocess

    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()


async def test_create_repo_in_a_missing_folder(client, session, tmp_path: Path):
    from sqlalchemy import select

    from app.db.models import Event

    target = tmp_path / "nested" / "shop"
    body = {"name": "Shop", "description": "Sells things.", "repo_path": str(target)}
    r = await client.post("/api/projects", json={**body, "create_repo": True})
    assert r.status_code == 201, r.text
    p = r.json()
    assert p["repo_path"] == str(target.resolve()) and p["default_branch"] == "main"
    assert (target / "README.md").read_text() == "# Shop\n\nSells things.\n"
    ignore = (target / ".gitignore").read_text()
    assert "__pycache__/" in ignore and "node_modules/" in ignore and ".env" in ignore
    assert _git_out(target, "log", "--format=%s") == "Initial commit"
    assert _git_out(target, "status", "--porcelain") == ""
    assert sorted(_git_out(target, "ls-files").splitlines()) == [".gitignore", "README.md"]
    types = (await session.scalars(select(Event.type).where(Event.project_id == p["id"]))).all()
    assert "project.repo_created" in types


async def test_create_repo_in_an_empty_folder(client, tmp_path: Path):
    target = tmp_path / "empty"
    target.mkdir()
    r = await client.post(
        "/api/projects",
        json={"name": "Empty", "repo_path": str(target), "create_repo": True},
    )
    assert r.status_code == 201, r.text
    assert (target / "README.md").read_text() == "# Empty\n"
    assert _git_out(target, "rev-parse", "--abbrev-ref", "HEAD") == "main"


async def test_create_repo_uses_an_existing_git_repo_as_is(client, session, git_repo: Path):
    from sqlalchemy import select

    from app.db.models import Event

    before = _git_out(git_repo, "rev-parse", "HEAD")
    r = await client.post(
        "/api/projects", json={"name": "Old", "repo_path": str(git_repo), "create_repo": True}
    )
    assert r.status_code == 201, r.text
    assert _git_out(git_repo, "rev-parse", "HEAD") == before  # no new commit
    assert not (git_repo / ".gitignore").exists()
    types = (await session.scalars(select(Event.type))).all()
    assert "project.repo_created" not in types


async def test_create_repo_refuses_a_non_empty_non_git_folder(client, tmp_path: Path):
    target = tmp_path / "stuff"
    target.mkdir()
    (target / "notes.txt").write_text("mine")
    r = await client.post(
        "/api/projects", json={"name": "X", "repo_path": str(target), "create_repo": True}
    )
    assert r.status_code == 422
    assert "not empty and is not a git repository" in r.json()["detail"]
    assert sorted(p.name for p in target.iterdir()) == ["notes.txt"]  # untouched
    # a file in the way is refused too
    r = await client.post(
        "/api/projects",
        json={"name": "Y", "repo_path": str(target / "notes.txt"), "create_repo": True},
    )
    assert r.status_code == 422 and "not a folder" in r.json()["detail"]


async def test_use_existing_repo_still_requires_a_repo(client, tmp_path: Path):
    r = await client.post("/api/projects", json={"name": "Z", "repo_path": str(tmp_path / "nope")})
    assert r.status_code == 422
    assert not (tmp_path / "nope").exists()  # never created without create_repo


async def test_create_repo_needs_an_absolute_path(client):
    r = await client.post(
        "/api/projects", json={"name": "R", "repo_path": "relative/dir", "create_repo": True}
    )
    assert r.status_code == 422 and "absolute" in r.json()["detail"]


async def test_project_defaults(client, monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "projects_root", r"E:\Repos")
    assert (await client.get("/api/projects/defaults")).json() == {"projects_root": r"E:\Repos"}
    monkeypatch.setattr(get_settings(), "projects_root", "")
    assert (await client.get("/api/projects/defaults")).json() == {"projects_root": None}
