"""The Hebrew name of a dictionary entry: research asks for it, the chat's tool stays as it was."""

from unittest.mock import AsyncMock

from chat.V2.agent.sefaria_client import SefariaClient

ANSWER = {"hits": {"hits": [{"_source": {"ref": "Jastrow, x", "heRef": "יסטרוב, א"}}]}}


async def test_the_hebrew_name_is_given_only_when_asked_for():
    client = SefariaClient(api_key=None)
    client._search = AsyncMock(return_value=ANSWER)

    [asked] = await client.search_in_dictionaries("x", with_he_ref=True)
    [plain] = await client.search_in_dictionaries("x")

    assert asked["he_ref"] == "יסטרוב, א"
    assert "he_ref" not in plain
