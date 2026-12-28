"""El supervisor no pierde avisos ni inunda el registro (R-47)."""

import os
import re
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).with_name("nas") / "supervisor_contenedores.sh"
NAMES = re.search(r'^ESPERADOS="([^$]*)', SCRIPT.read_text(), re.MULTILINE)[1].split()


class Nas:
    """Directorio de estado, docker y sendmail falsos para una corrida aislada."""

    def __init__(self, tmp: Path):
        self.state_dir, self.outbox, self.tmp = tmp / "estado", tmp / "outbox", tmp
        self.mail_works, self.containers_ok = True, True
        self.docker = tmp / "docker"
        self.set_docker(present=True)
        sendmail = tmp / "sendmail"
        sendmail.write_text(
            f'#!/bin/sh\n[ -e "{tmp}/mail_ok" ] || {{ echo invalid_grant; exit 1; }}\n'
            f'cat >> "{self.outbox}"\n'
        )
        sendmail.chmod(0o700)
        self.script = tmp / "supervisor_contenedores.sh"
        self.script.write_text(
            SCRIPT.read_text()
            .replace("/usr/sbin/ssmtp", str(sendmail))
            .replace("/usr/sbin/sendmail", str(sendmail))
            .replace("D=docker\n", "D=docker-inexistente\n")
        )
        (tmp / "supervisor_email").write_text("ops@example.com\n")

    def set_docker(self, present: bool):
        self.docker.unlink(missing_ok=True)
        if present:
            self.docker.write_text(f'#!/bin/sh\ncat "{self.tmp}/ps"\n')
            self.docker.chmod(0o700)

    def run(self):
        state = "running" if self.containers_ok else "exited"
        ps = "".join(f"{n}|{state}|Up 1 hour\n" for n in NAMES)
        (self.tmp / "ps").write_text(ps)
        (self.tmp / "mail_ok").unlink(missing_ok=True)
        if self.mail_works:
            (self.tmp / "mail_ok").touch()
        (self.state_dir / "ultimo_run").unlink(missing_ok=True)
        result = subprocess.run(
            ["sh", str(self.script)],
            env={
                "PATH": os.environ["PATH"],
                "DOCKER_BIN": str(self.docker),
                "SUPERVISOR_DIR": str(self.state_dir),
                "BACKUP_OPS": str(self.tmp / "sin-copias"),
            },
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, result.stderr
        assert result.stderr == ""

    def age(self, name: str, seconds: int):
        """Envejece la marca de tiempo guardada en un fichero de estado."""
        path = self.state_dir / name
        path.write_text(
            re.sub(r"(?m)^\d+$", lambda m: str(int(m[0]) - seconds), path.read_text())
        )

    @property
    def state(self):
        return (self.state_dir / "estado").read_text().splitlines()[0]

    @property
    def log(self):
        return (self.state_dir / "supervisor.log").read_text()

    @property
    def subjects(self):
        text = self.outbox.read_text() if self.outbox.exists() else ""
        return re.findall(r"(?m)^Subject: (.*)$", text)


@pytest.fixture
def nas(tmp_path):
    return Nas(tmp_path)


def test_unsent_alert_is_retried_hourly_until_it_goes_out(nas):
    nas.containers_ok = nas.mail_works = False
    nas.run()
    nas.run()
    assert nas.state != "mal" and nas.state != "ok"
    assert nas.log.count("NO ENVIADO") == 1  # la segunda corrida no insiste
    nas.age("estado", 3600)
    nas.run()
    assert nas.log.count("NO ENVIADO") == 2
    nas.mail_works = True
    nas.age("estado", 3600)
    nas.run()
    assert nas.subjects == ["[NAS] contenedores caídos o insanos"]
    assert nas.state == "mal"


def test_failed_reminder_is_retried_within_the_hour_and_recovery_is_announced(nas):
    nas.containers_ok = False
    nas.run()
    nas.age("estado", 21600)
    nas.mail_works = False
    nas.run()
    nas.run()
    assert nas.log.count("NO ENVIADO") == 1
    nas.mail_works = True
    nas.age("estado", 3600)
    nas.run()
    nas.containers_ok = True
    nas.run()
    assert [s.split()[1] for s in nas.subjects] == [
        "contenedores",
        "SIGUE",
        "recuperado:",
    ]
    assert nas.state == "ok"


def test_recovery_nobody_was_told_about_is_silent(nas):
    nas.containers_ok = nas.mail_works = False
    nas.run()
    nas.containers_ok = nas.mail_works = True
    nas.run()
    assert nas.subjects == [] and nas.state == "ok"


def test_empty_state_file_still_alerts(nas):
    nas.state_dir.mkdir()
    (nas.state_dir / "estado").touch()
    nas.containers_ok = False
    nas.run()
    assert nas.state == "mal" and len(nas.subjects) == 1


def test_missing_recipient_is_logged_without_dying(nas):
    (nas.tmp / "supervisor_email").unlink()
    nas.containers_ok = False
    nas.run()
    assert "NO ENVIADO (sin destinatario" in nas.log
    assert nas.subjects == []


def test_missing_docker_binary_waits_fifteen_minutes(nas):
    nas.set_docker(present=False)
    nas.run()
    assert "docker aún no disponible" in nas.log
    assert "MAL:" not in nas.log and nas.subjects == []
    nas.age("docker_ausente", 901)
    nas.run()
    assert nas.subjects == ["[NAS] contenedores caídos o insanos"]
    nas.set_docker(present=True)
    nas.run()
    assert nas.state == "ok"
    assert not (nas.state_dir / "docker_ausente").exists()


def test_log_is_trimmed_keeping_the_tail(nas):
    nas.state_dir.mkdir()
    (nas.state_dir / "supervisor.log").write_text("vieja\n" * 200_000 + "última\n")
    nas.containers_ok = False
    nas.run()
    assert len(nas.log) < 100_000
    assert "última" in nas.log and "ENVIADO" in nas.log


def test_no_personal_address_by_default():
    assert re.findall(r"[\w.]+@\w+\.\w+", SCRIPT.read_text()) == []
