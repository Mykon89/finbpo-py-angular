import asyncio
from contextlib import asynccontextmanager, suppress

from fastapi import APIRouter, Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import settings
from app.routers import admin, auth, comissao_produtor, parceiros, decisoes, fechamento_mensal, cnpj, corretagem, entidades, relatorios, titulos, transacoes
from app.mcp_server import app_mcp, ciclo_de_vida
from app.acesso import autorizar
import app.services.conciliacao_pagar  # noqa: F401  (registra os tipos de pergunta do PAGAR)
from app.services.auditoria import Auditoria


@asynccontextmanager
async def lifespan(_: FastAPI):
    from app.services.pasta_monitorada import vigiar

    tarefa = asyncio.create_task(vigiar()) if settings.tarefas_automaticas else None  # pasta + tarefas diárias
    async with ciclo_de_vida():
        yield
    if tarefa:
        tarefa.cancel()
        with suppress(asyncio.CancelledError):
            await tarefa


app = FastAPI(title="FinBPO", version="0.1.0", lifespan=lifespan)
app.add_middleware(Auditoria)
from fastapi.middleware.gzip import GZipMiddleware  # noqa: E402

app.add_middleware(GZipMiddleware, minimum_size=1000)  # listas grandes (440 comissões) chegam ~5x menores
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

api = APIRouter(prefix="/api")
api.include_router(auth.router)
api.include_router(admin.router)
api.include_router(fechamento_mensal.admin)
protegido = [Depends(autorizar)]
for r in (cnpj.router, entidades.router, titulos.router, transacoes.router, relatorios.router, corretagem.router, decisoes.router, fechamento_mensal.router, comissao_produtor.router, parceiros.router):
    api.include_router(r, dependencies=protegido)
app.include_router(api)


@app.get("/api/saude", tags=["infra"])
def saude():
    return {"status": "ok"}


def _raiz():
    """Conector MCP em /mcp; na versão online, o resto é a tela (Angular), com /rota caindo no index.html."""
    from pathlib import Path

    if not settings.frontend_dir or not Path(settings.frontend_dir).is_dir():
        return app_mcp
    from starlette.exceptions import HTTPException
    from starlette.staticfiles import StaticFiles

    class Telas(StaticFiles):
        async def get_response(self, path, scope):
            try:
                return await super().get_response(path, scope)
            except HTTPException as e:
                if e.status_code != 404 or path.startswith("api") or "." in path.rsplit("/", 1)[-1]:
                    raise  # API e arquivos (.js, .png) inexistentes: 404 de verdade; rota da tela: index.html
                return await super().get_response("index.html", scope)

    telas = Telas(directory=settings.frontend_dir, html=True)

    async def raiz(scope, receive, send):
        if scope["type"] == "http" and scope["path"].rstrip("/") != "/mcp":
            await telas(scope, receive, send)
        else:
            await app_mcp(scope, receive, send)

    return raiz


# montado por último: as rotas da API têm prioridade
app.mount("/", _raiz())
