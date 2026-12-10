import scripts.check_core_release as check


def _fake_runtime(monkeypatch, names):
    services = {
        name: {"image": f"image:{name}", "container_name": f"container-{name}"}
        for name in names
    }
    monkeypatch.setattr(
        check,
        "_compose_json",
        lambda *args: {"services": services},
    )
    monkeypatch.setattr(check, "_id_de_imagen", lambda reference: "sha256:same")
    monkeypatch.setattr(check, "_id_de_contenedor", lambda name: "sha256:same")


def test_accepts_exact_four_service_topology(monkeypatch):
    _fake_runtime(monkeypatch, check.SERVICIOS_OBLIGATORIOS)

    failures, count = check._revisa_imagenes()

    assert failures == []
    assert count == 4


def test_a_fifth_core_service_is_checked_too(monkeypatch):
    """A-75: un `core-*` nuevo entra en la comprobación sin tocar la lista."""
    _fake_runtime(
        monkeypatch, (*check.SERVICIOS_OBLIGATORIOS, "core-new-worker", "core-migrate")
    )
    monkeypatch.setattr(
        check,
        "_id_de_contenedor",
        lambda name: None if name == "container-core-new-worker" else "sha256:same",
    )

    failures, count = check._revisa_imagenes()

    assert count == 5
    assert failures == [
        "core-new-worker: no hay contenedor «container-core-new-worker» en marcha"
    ]


def test_rejects_capture_still_declared(monkeypatch):
    _fake_runtime(monkeypatch, (*check.SERVICIOS_OBLIGATORIOS, "core-capture"))

    failures, _ = check._revisa_imagenes()

    assert failures == ["core-capture: el compose aún declara la captura retirada"]


def test_remote_compose_uses_standalone_binary_and_live_file(monkeypatch):
    called = []

    def run(command, **kwargs):
        called.append(command)
        return check.subprocess.CompletedProcess(command, 0, '{"services": {}}', "")

    monkeypatch.setattr(check, "SSH_HOST", "nas")
    monkeypatch.setattr(check, "COMPOSE_BIN", "/qnap/docker-compose")
    monkeypatch.setattr(check, "COMPOSE_FILE", "/deploy/core.configured.yml")
    monkeypatch.setattr(check, "COMPOSE_PROJECT_NAME", "swissjob-r5")
    monkeypatch.setattr(check.subprocess, "run", run)

    assert check._compose_json("config", "--format", "json") == {"services": {}}
    assert called == [
        [
            "ssh",
            "nas",
            "/qnap/docker-compose -p swissjob-r5 -f /deploy/core.configured.yml config --format json",
        ]
    ]


def test_remote_ready_is_fetched_inside_api_container(monkeypatch):
    called = []

    def run(command):
        called.append(command)
        return check.subprocess.CompletedProcess(
            command,
            0,
            '{"status":"ready","release":"abc","authoritative":true}',
            "",
        )

    monkeypatch.setattr(check, "SSH_HOST", "nas")
    monkeypatch.setattr(check, "DOCKER_BIN", "/qnap/docker")
    monkeypatch.setattr(check, "READY_CONTAINER", "core-api")
    monkeypatch.setattr(check, "REMOTE_READY_URL", "http://127.0.0.1:8000")
    monkeypatch.setattr(check, "_run", run)

    assert check._ready_json("http://unused")["status"] == "ready"
    assert called[0][:5] == [
        "/qnap/docker",
        "exec",
        "core-api",
        "python",
        "-c",
    ]
    assert "http://127.0.0.1:8000/v1/ready" in called[0][5]
