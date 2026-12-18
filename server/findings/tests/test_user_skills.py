"""Users' own skills: saved unpublished, their findings recorded but not listed."""

import json

import pytest

from findings import service
from findings.models import UserSkill

from .conftest import OTHER_USER, USER, payload, write_token

SKILL = {
    "name": "mishna-dual-teaching-finder",
    "description": "Find where the Gemara reads a Mishna's odd wording as teaching two things.",
    "skill_md": "---\nname: mishna-dual-teaching-finder\n---\n# Method\n\nRead **closely**.\n",
}

pytestmark = pytest.mark.django_db


def post_skill(client, body, user=USER):
    return client.post(
        "/api/skills",
        data=json.dumps(body),
        content_type="application/json",
        HTTP_AUTHORIZATION=f"Bearer {write_token(user)}",
    )


def test_save_skill_creates_then_updates_with_a_new_version(client):
    first = post_skill(client, SKILL)
    assert first.status_code == 201
    assert first.json()["skill"] == {
        "name": SKILL["name"],
        "description": SKILL["description"],
        "version": "1",
        "published": False,
        "url": "https://chat.test/findings/skills/mishna-dual-teaching-finder/",
    }
    same = post_skill(client, SKILL)
    assert (same.status_code, same.json()["skill"]["version"]) == (200, "1")
    changed = post_skill(client, {**SKILL, "skill_md": SKILL["skill_md"] + "More.\n"})
    assert (changed.status_code, changed.json()["skill"]["version"]) == (200, "2")
    assert UserSkill.objects.get().sefaria_user_id == USER


@pytest.mark.parametrize(
    "body, status, message",
    [
        ({**SKILL, "name": "Bad Name"}, 400, "lowercase"),
        ({**SKILL, "name": "example-halachic-reading"}, 409, "Sefaria skill already"),
        ({**SKILL, "name": "sefaria-linked-asset"}, 409, "Sefaria skill already"),
        ({**SKILL, "skill_md": ""}, 400, "`skill_md` is required"),
        ({**SKILL, "description": "x" * 1025}, 400, "at most 1024"),
    ],
)
def test_save_skill_refuses(client, body, status, message):
    response = post_skill(client, body)
    assert response.status_code == status
    assert message in response.json()["error"]


def test_save_skill_needs_a_write_token(client):
    response = client.post("/api/skills", data=json.dumps(SKILL), content_type="application/json")
    assert response.status_code == 401


def test_another_users_name_is_refused(client):
    post_skill(client, SKILL)
    response = post_skill(client, SKILL, user=OTHER_USER)
    assert response.status_code == 409
    assert UserSkill.objects.get().sefaria_user_id == USER


def test_a_finding_with_an_own_skill_is_recorded_but_not_listed(client, sheets):
    post_skill(client, SKILL)
    sheets.add(1001, expanded=["Genesis 1:1", "Genesis 1:2", "Psalms 16:8"])
    finding, created = service.record(USER, payload(skill=SKILL["name"]))
    assert created and finding.skill == SKILL["name"] and finding.method == ""

    assert not service.visible().filter(pk=finding.pk).exists()
    assert client.get("/api/findings/ref/Genesis.1").json()["findings"] == []
    assert client.get("/api/findings", {"q": "lion"}).json()["count"] == 0

    detail = client.get(f"/api/findings/{finding.id}")
    assert detail.status_code == 200
    assert detail.json()["finding"]["published"] is False

    page = client.get(f"/findings/{finding.id}/")
    assert page.status_code == 200 and b"Unpublished." in page.content
    assert page["X-Robots-Tag"] == "noindex"


def test_another_user_cannot_save_with_my_skill(client, sheets):
    post_skill(client, SKILL)
    sheets.add(1001, owner=OTHER_USER)
    with pytest.raises(service.FindingError, match="Unknown skill"):
        service.record(OTHER_USER, payload(skill=SKILL["name"]))


def test_published_findings_say_so(make, client):
    finding = make()
    assert client.get(f"/api/findings/{finding.id}").json()["finding"]["published"] is True


def test_the_unpublished_skill_page_opens_by_link(client, sheets):
    post_skill(client, SKILL)
    sheets.add(1001, expanded=["Genesis 1:1", "Genesis 1:2", "Psalms 16:8"])
    service.record(USER, payload(skill=SKILL["name"], title="Two teachings"))
    page = client.get("/findings/skills/mishna-dual-teaching-finder/")
    assert page.status_code == 200
    assert b"Unpublished." in page.content and b"Two teachings" in page.content
    assert b"<strong>closely</strong>" in page.content
    assert page["X-Robots-Tag"] == "noindex"
    # Not on the home page's lists.
    assert b"mishna-dual-teaching-finder" not in client.get("/findings/").content


def test_skill_html_is_not_rendered(client):
    post_skill(client, {**SKILL, "skill_md": "<script>alert(1)</script>\n[x](javascript:alert(1))"})
    page = client.get("/findings/skills/mishna-dual-teaching-finder/")
    assert b"<script>alert(1)" not in page.content
    assert b'href="javascript:' not in page.content


def test_unknown_skill_page_is_404(client):
    assert client.get("/findings/skills/nope/").status_code == 404
