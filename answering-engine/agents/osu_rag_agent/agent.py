"""ADK entry point for the OSU Website Expert.

``adk api_server --a2a <this folder's parent>`` serves every folder here that
holds an ``agent.json``. The folder's name becomes the A2A address, so this
folder stays ``osu_rag_agent`` and the code lives in ``owe_answering_engine``.
"""

from owe_answering_engine.agent import root_agent

__all__ = ["root_agent"]
