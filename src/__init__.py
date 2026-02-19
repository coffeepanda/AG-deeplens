from aethergraph.runtime import register_context_service, list_ext_context_services
from .ext_services.aider import AiderService, Materials

from .agents.deeplens_coder import deeplens_code_agent
from .agents.doc_ingestor import deeplens_kb_ingest

register_context_service(
    "aider",
    AiderService(
        aider_executable="aider",   # same as what you type in your shell
        default_model=None,         # let .env / .aider.conf.yml decide
        env=None,                   # inherit AG process env (OPENAI_API_KEY etc)
    ),
)

register_context_service("materials", Materials(table={}))