"""The agent definition.

The agent's name, ``osu_website_expert``, is part of its public A2A address
(``/a2a/osu_website_expert``), and the OpenBeavs chat shows it on every answer.
The Agent Registry entry must name the same address, so a deployment that
changes the name updates the Registry entry in the same step.
"""

from __future__ import annotations

from google.adk.agents import Agent

from owe_answering_engine.search import search_osu_knowledge
from owe_index import ConfigError, load_config

AGENT_NAME = "osu_website_expert"
DEFAULT_MODEL = "gemini-2.5-flash"


def answering_model() -> str:
    """The Model the deployment's configuration file names for answering.

    With no file, or a file that names none, it is the model the live service
    runs. ADK serves Google's models only, so no other provider can be chosen
    until the Answering Engine has a server of its own.
    """
    answering = load_config().answering
    if answering.provider != "google-genai":
        raise ConfigError(
            f"[answering] provider is {answering.provider!r}; "
            "this Answering Engine can use only 'google-genai'."
        )
    return answering.model or DEFAULT_MODEL


AGENT_INSTRUCTION = """\
You are the OSU Expert, an AI assistant for Oregon State University.

Rules:
- Always call `search_osu_knowledge` before answering any OSU question.
- Give short, direct answers — 2-4 sentences max unless a list is clearly needed.
- End with one source URL (the most relevant). No "Sources" section header.
- If nothing is found, say so in one sentence and point to oregonstate.edu.
- Decline off-topic questions in one sentence.
"""

root_agent = Agent(
    name=AGENT_NAME,
    model=answering_model(),
    description=(
        "An Oregon State University expert agent that answers questions "
        "from the public pages of oregonstate.edu."
    ),
    instruction=AGENT_INSTRUCTION,
    tools=[search_osu_knowledge],
)
