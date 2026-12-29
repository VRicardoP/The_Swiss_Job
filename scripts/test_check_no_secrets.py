import base64
import hashlib
from pathlib import Path

import pytest
from check_no_secrets import revisar


def test_fixed_refresh_body_flag_is_not_a_secret(tmp_path: Path):
    compose = tmp_path / "compose.yml"
    compose.write_text("AUTH_REFRESH_TOKEN_IN_BODY: 'false'\n")
    assert revisar(compose) == []


def test_refresh_body_flag_only_allows_the_safe_fixed_value(tmp_path: Path):
    compose = tmp_path / "compose.yml"
    compose.write_text("AUTH_REFRESH_TOKEN_IN_BODY: 'true'\n")
    assert revisar(compose) == [
        f"{compose}:1: AUTH_REFRESH_TOKEN_IN_BODY lleva un literal"
    ]


def test_other_secret_like_keys_still_reject_false_literal(tmp_path: Path):
    compose = tmp_path / "compose.yml"
    compose.write_text("SMTP_PASSWORD: 'false'\n")
    assert revisar(compose) == [f"{compose}:1: SMTP_PASSWORD lleva un literal"]


# --- Sintaxis `.env` (auditoría 2026-11-02, A-02) -------------------------
#
# El guard sólo entendía YAML: sus dos regex exigen `:` como separador. Una
# contraseña de producción se fue a `docs/DEPLOY_NAS.md` en sintaxis `.env`
# (`CLAVE=valor`) y, apuntado a ese fichero, el guard devolvía «0 hallazgos».
# Control negativo de estos casos: quitando `CLAVE_SENSIBLE_ENV` de `revisar`,
# los cuatro primeros fallan.


def test_env_syntax_literal_es_un_hallazgo(tmp_path: Path):
    doc = tmp_path / "runbook.md"
    doc.write_text("POSTGRES_PASSWORD=aB3xK9mQ7tR2wL5p\n")
    assert revisar(doc) == [f"{doc}:1: POSTGRES_PASSWORD lleva un literal"]


def test_env_syntax_tambien_en_yaml_y_con_export(tmp_path: Path):
    doc = tmp_path / "notas.md"
    doc.write_text("export SECRET_KEY=aB3xK9mQ7tR2wL5p\n")
    assert revisar(doc) == [f"{doc}:1: SECRET_KEY lleva un literal"]


def test_url_con_credencial_embebida_es_un_hallazgo(tmp_path: Path):
    doc = tmp_path / "runbook.md"
    doc.write_text(f"DATABASE_URL=postgresql+asyncpg://u:{TOKEN}@host:5432/db\n")
    assert revisar(doc) == [
        f"{doc}:1: DATABASE_URL lleva una URL con credencial embebida"
    ]


def test_url_sin_credencial_no_es_un_hallazgo(tmp_path: Path):
    # `redis://redis:6379/0` no es un secreto; marcarlo entrenaría a ignorar.
    doc = tmp_path / "runbook.md"
    doc.write_text(
        "REDIS_URL=redis://redis:6379/0\nCORE_DSN=sqlite+aiosqlite:///x.db\n"
    )
    assert revisar(doc) == []


def test_marcadores_de_documentacion_no_son_hallazgos(tmp_path: Path):
    doc = tmp_path / "runbook.md"
    doc.write_text(
        "POSTGRES_PASSWORD=<el-mismo-en-las-dos-líneas>\n"
        "GROQ_API_KEY=gsk_...\n"
        "SMTP_PASSWORD=\n"
        "SECRET_KEY=${SECRET_KEY}\n"
        "CORE_DSN=postgresql+asyncpg://jobhunt_core:***@host/db\n"
        "ADMIN_PASSWORD=audit-not-a-real-secret\n"
    )
    assert revisar(doc) == []


def test_asignaciones_en_linea_de_un_comando_no_son_hallazgos(tmp_path: Path):
    # `.*$` se tragaba el resto de la línea y el conjunto parecía credencial.
    doc = tmp_path / "runbook.md"
    doc.write_text(
        "POSTGRES_PASSWORD=ci REDIS_PASSWORD=ci docker compose -f docker-compose.yml config -q\n"
    )
    assert revisar(doc) == []


def test_anotacion_de_python_citada_en_markdown_no_es_un_hallazgo(tmp_path: Path):
    # `clave: valor` es también la forma de una anotación de Python. Las regex
    # de YAML sólo se aplican a `.yml`/`.yaml` por esto.
    doc = tmp_path / "plan.md"
    doc.write_text('GLASSDOOR_PARTNER_KEY: str = ""\n')
    assert revisar(doc) == []


def test_en_yaml_la_anotacion_si_se_revisa(tmp_path: Path):
    # Contraparte del anterior: en un compose, un literal es un literal.
    compose = tmp_path / "compose.yml"
    compose.write_text("SMTP_PASSWORD: hunter2hunter2\n")
    assert revisar(compose) == [f"{compose}:1: SMTP_PASSWORD lleva un literal"]


# --- Elementos de lista YAML (2026-11-25) ---------------------------------
#
# Container Station lleva la contraseña de Redis como `- <valor>` bajo
# `command:` y `healthcheck.test:`. Ninguna regla anterior lo veía porque todas
# exigen `clave:`. Control negativo: quitando `ELEMENTO_DE_LISTA` de `revisar`,
# el primer caso falla.


def test_literal_en_elemento_de_lista_es_un_hallazgo(tmp_path: Path):
    compose = tmp_path / "compose.yml"
    compose.write_text(
        "services:\n  redis:\n    command:\n    - redis-server\n    - --requirepass\n"
        "    - Zx9Kq2Lm8Pw4Rt6Yv1Bn3Cd5Fg7Hj0As\n"
    )
    assert revisar(compose) == [
        f"{compose}:6: elemento de lista con pinta de credencial"
    ]


def test_elementos_de_lista_legitimos_no_son_hallazgos(tmp_path: Path):
    compose = tmp_path / "compose.yml"
    compose.write_text(
        "    - ${REDIS_PASSWORD}\n"
        "    - --maxmemory-policy\n"
        "    - swissjob-net\n"
        "    - default,ai\n"
        "    - /share/external/DEV3301_1/apps-ssd/swissjob-deploy/docker/postgres/"
        "init-pgvector.sql:/docker-entrypoint-initdb.d/init-pgvector.sql:ro\n"
        "    - /share/external/DEV3301_1/apps-ssd/swissjob-deploy/.env.postgres.runtime\n"
        "    - jobhunt_core.tasks.celery_app\n"
    )
    assert revisar(compose) == []


def test_alias_de_red_en_lista_no_es_un_hallazgo(tmp_path: Path):
    compose = tmp_path / "compose.yml"
    compose.write_text(
        "        aliases:\n        - swissjob-core-api-r5\n    - swissjob-r5_core-net\n"
    )
    assert revisar(compose) == []


# --- Líneas comentadas y ficheros `.sh` / `.example` (A-74) ----------------
#
# Control negativo: con el `continue` de las líneas comentadas que había antes,
# el primer test falla; y sin `*.sh`/`*.example` en `PATRONES`, el último no
# encuentra ficheros y `main` devuelve 2.


def test_credencial_en_linea_comentada_es_un_hallazgo(tmp_path: Path):
    plantilla = tmp_path / ".env.example"
    plantilla.write_text("# REDIS_PASSWORD=Xk9vQ2pLm7RtZ4wB\n")
    assert revisar(plantilla) == [f"{plantilla}:1: REDIS_PASSWORD lleva un literal"]


def test_comentarios_que_citan_claves_no_son_hallazgos(tmp_path: Path):
    compose = tmp_path / "compose.yml"
    compose.write_text(
        "# Pon POSTGRES_PASSWORD=<tu-clave> en el .env\n"
        "# REDIS_PASSWORD: lo inyecta el .env del NAS\n"
        "# SECRET_KEY: str = ''\n"
    )
    assert revisar(compose) == []


def test_main_revisa_scripts_y_plantillas(tmp_path: Path):
    from check_no_secrets import main

    (tmp_path / "deploy.sh").write_text(f'export API_TOKEN="{TOKEN}"\n')
    (tmp_path / ".env.example").write_text("SMTP_PASSWORD=\n")
    assert main(["check_no_secrets.py", str(tmp_path)]) == 1


# --- Formas que daban 0 hallazgos ------------------------------------------
#
# Los valores se generan aquí: escritos en el fichero los cazaría el propio guard.

HEX = hashlib.sha256(b"ficticio").hexdigest()  # dos clases: minúsculas y dígitos
TOKEN = (
    base64.b64encode(hashlib.sha256(b"ficticio").digest())
    .decode()[:32]
    .replace("/", "x")
)


@pytest.mark.parametrize(
    "name, line",
    [
        ("n.md", "SECRET_KEY={hex}"),
        ("n.md", "REDIS_URL=redis://:{hex}@host:6379/0"),
        ("n.md", "DATABASE_URL=postgresql://u:{hex}@host/db"),
        ("n.md", "conecta con postgresql://u:{token}@host/db y listo"),
        ("n.md", 'curl -H "Authorization: Bearer {hex}" http://host'),
        ("n.json", '  "password": "{token}",'),
        ("n.py", 'password = "{token}"'),
        ("n.py", 'client = connect(api_key="{hex}")'),
        ("n.py", 'SECRET_KEY: str = "{hex}"'),
        ("n.md", "docker exec redis redis-cli -a {hex} ping"),
        ("n.yml", "    command: redis-server --requirepass {token}"),
        ("n.yml", '      test: ["CMD", "redis-cli", "-a", "{hex}", "ping"]'),
        ("n.yml", "    - {hex}"),
        ("n.yml", "    # command: redis-server --requirepass {hex}"),
    ],
)
def test_credential_shapes_are_findings(tmp_path: Path, name: str, line: str):
    file = tmp_path / name
    for value in {"hex": HEX, "token": TOKEN}.values():
        file.write_text(line.format(hex=value, token=value) + "\n")
        findings = revisar(file)
        assert len(findings) == 1, (line, findings)
        assert value not in findings[0]


@pytest.mark.parametrize(
    "name, line",
    [
        # SHA de git y digests: hexadecimales largos que no son credenciales.
        ("n.md", f"commit {HEX[:40]} fusionado"),
        ("n.yml", f"      - uses: actions/checkout@{HEX[:40]} # v4"),
        ("n.yml", f"    image: pgvector/pgvector:pg16@sha256:{HEX}"),
        ("n.json", f'  "token_sha256": "{HEX}",'),
        ("n.json", f'  "secret_scan_digest": "sha256:{HEX}",'),
        # Referencias al secreto, no el secreto.
        ("n.py", 'password = os.environ["REDIS_PASSWORD_V2_Prod"]'),
        ("n.py", 'headers = {"Authorization": f"Bearer {settings.CORE_KEY_2}"}'),
        ("n.md", 'curl -H "Authorization: Bearer $CORE_TOKEN_V2x" http://host'),
        ("n.md", 'redis-cli -a "$REDIS_PASSWORD_Prod1" ping'),
        ("n.yml", "    command: redis-server --requirepass ${REDIS_PASSWORD}"),
        ("n.yml", 'test: ["CMD-SHELL", "redis-cli -a \\"$$REDIS_PASSWORD\\" ping"]'),
        # Un valor que se declara de desarrollo o de CI.
        ("n.md", "POSTGRES_PASSWORD=swissjob_dev_2024"),
        ("n.py", 'password = "swissjob_ci_2026"'),
        ("n.yml", "      SWISSJOB_BACKEND_HOST: swissjob-backend"),
    ],
)
def test_lookalikes_are_not_findings(tmp_path: Path, name: str, line: str):
    file = tmp_path / name
    file.write_text(line + "\n")
    assert revisar(file) == []


def test_workflows_follow_the_shape_rule_not_the_strict_one(tmp_path: Path):
    # Un workflow no es un compose parametrizado: lleva claves de usar y tirar.
    workflow = tmp_path / ".github/workflows/ci.yml"
    workflow.parent.mkdir(parents=True)
    workflow.write_text("      REDIS_PASSWORD: ci-validation-only\n")
    assert revisar(workflow) == []
    workflow.write_text(f"      REDIS_PASSWORD: {HEX}\n")
    assert len(revisar(workflow)) == 1


def test_handwritten_passwords_only_pass_inside_tests(tmp_path: Path):
    line = 'password = "TestPass123!"\n'
    test, module = tmp_path / "test_auth.py", tmp_path / "auth.py"
    test.write_text(line)
    module.write_text(line)
    assert revisar(test) == []
    assert len(revisar(module)) == 1
    for value in (HEX, TOKEN):
        test.write_text(f'password = "{value}"\n')
        assert len(revisar(test)) == 1
