# ODK: what was left in place, and what still ties it to the OWE

`odk_agent/`, `odk_dashboard/`, and `odk_pipeline.py` implement OpenBeavs Department Knowledge (ODK), a different expert with its own data, owners, and review workflow. The restructure did not move, edit, reformat, or delete any of these files. The decision on ODK's future (its own repository, or retirement) is open.

## Remaining coupling

| Coupling | Where | Effect |
|---|---|---|
| ODK's agent searches the OWE's collection directly | `odk_agent/agent.py` lines 36, 58–62, 110–116 read `FIRESTORE_COLLECTION` (default `osu-knowledge`) | ODK is the only code besides the OWE that reads the OWE's index. A change to the chunk fields or the embedding settings would break it silently. If ODK needs OWE knowledge, it should ask the OWE over A2A. |
| ODK defines the embedding model and size itself | `odk_agent/agent.py` lines 39–40; `odk_pipeline.py` lines 59–60 | These two copies are outside `owe_index`. They match today (`gemini-embedding-001`, 768). The single-definition test excludes ODK by name. |
| ODK reads the same `.env` | `odk_agent/agent.py` line 32 loads `../.env`; `odk_pipeline.py` and `odk_dashboard/app.py` call `load_dotenv()` | ODK and the OWE share `GOOGLE_API_KEY`, `GCP_PROJECT_ID`, and `FIRESTORE_COLLECTION` when run from one checkout. |
| Same Firestore database and project | `odk_pipeline.py` line 64 writes `odk-knowledge` | Separate collection (128 documents on 2026-11-30), same database, same writer permissions. |

## What the restructure changed for ODK

- `deploy_agent.py` moved to `answering-engine/deploy/deploy.py` and now deploys only the OWE's answering engine. The old script could deploy any agent folder; `odk_agent/` has no `Dockerfile`, and no ODK service exists in the Cloud project, so nothing deployed is affected.
- The root `requirements.txt` and `agent_requirements.txt` were removed. ODK's dashboard has its own `odk_dashboard/requirements.txt`, which already lists everything `odk_pipeline.py` imports. `odk_agent/` needs `google-adk[a2a]`, `google-genai`, `google-cloud-firestore`, and `python-dotenv`, which it previously took from `agent_requirements.txt`; install them directly if you run it.
- ODK is excluded from the workspace, from lint, and from both images.

## When ODK is separated

1. Move the three paths to their own repository.
2. Replace `search_osu_knowledge` in `odk_agent/agent.py` with an A2A call to the OWE, or drop it.
3. Remove ODK's names from `pyproject.toml` (`extend-exclude`), `.dockerignore`, `.gcloudignore`, and `tests/end-to-end/test_package_isolation.py`.
