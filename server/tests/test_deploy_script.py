"""用假的 Compose 执行完整部署流程，确认升级失败时不会停掉旧服务。"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "deploy" / "install.sh"


def bash_path() -> str:
    if os.name == "nt":
        git_bash = Path("C:/Program Files/Git/bin/bash.exe")
        if git_bash.is_file():
            return str(git_bash)
    executable = shutil.which("bash")
    if not executable:
        pytest.skip("需要 Bash 验证部署脚本")
    return executable


def deploy(tmp_path: Path, failure: str = "", *, stun: bool = False) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    for name in ("docker-compose.yml", ".env.example"):
        (tmp_path / name).write_bytes((ROOT / "deploy" / name).read_bytes())
    env_file = tmp_path / ".env"
    if not env_file.exists():
        env_file.write_bytes(b"OMIOCLINK_JWT_SECRET=keep-existing-secret\nOMIOCLINK_ALLOW_REGISTRATION=false\n")
    events = tmp_path / "commands.log"
    events.write_text("", encoding="utf-8")
    # 只替换外部依赖，参数处理、配置保留和部署先后顺序均使用正式脚本。
    harness = r'''
source "$1"
ensure_root() { :; }
setup_logging() { LOG_FILE="$INSTALL_DIR/deploy-test.log"; }
detect_docker() { COMPOSE=(mock_compose); }
wait_healthy() { :; }
sleep() { :; }
pulls=0
mock_compose() {
  printf '%s\n' "$*" >> "$DEPLOY_TEST_LOG"
  if [[ "$*" == "config -q" && "$DEPLOY_TEST_FAILURE" == "config" ]]; then return 1; fi
  if [[ "$*" == *pull ]]; then
    pulls=$((pulls + 1))
    if [[ "$DEPLOY_TEST_FAILURE" == "pull" || "$DEPLOY_TEST_FAILURE" == "retry" && "$pulls" -eq 1 ]]; then return 1; fi
  fi
  return 0
}
shift
main "$@"
'''
    result = subprocess.run(
        [bash_path(), "-c", harness, "deploy-test", SCRIPT.as_posix(), "--dir", tmp_path.as_posix(),
         *( ["--stun", "stun.example"] if stun else ["--no-stun"] )],
        env={**os.environ, "DEPLOY_TEST_LOG": events.as_posix(), "DEPLOY_TEST_FAILURE": failure},
        text=True, encoding="utf-8", capture_output=True, timeout=15, check=False,
    )
    return result, events.read_text("utf-8").splitlines()


@pytest.mark.parametrize("failure", ["config", "pull"])
def test_deploy_failure_keeps_running_service_and_secrets(tmp_path: Path, failure: str) -> None:
    result, commands = deploy(tmp_path, failure)
    assert result.returncode != 0, result.stdout + result.stderr
    assert all("down" not in command and "up" not in command for command in commands)
    assert commands == (["config -q"] if failure == "config" else ["config -q", "pull", "pull"])
    assert "OMIOCLINK_JWT_SECRET=keep-existing-secret" in (tmp_path / ".env").read_text("utf-8")


@pytest.mark.parametrize("stun", [False, True])
def test_deploy_retry_and_repeat_preserve_config_and_volumes(tmp_path: Path, stun: bool) -> None:
    result, commands = deploy(tmp_path, "retry", stun=stun)
    assert result.returncode == 0, result.stdout + result.stderr
    prefix = "--profile stun " if stun else ""
    assert commands == ["config -q", prefix + "pull", prefix + "pull", "down --remove-orphans", prefix + "up -d"]
    assert all("-v" not in command for command in commands)
    before = (tmp_path / ".env").read_bytes()
    assert b"OMIOCLINK_JWT_SECRET=keep-existing-secret" in before
    assert not stun or b"OMIOCLINK_ICE_SERVERS=stun:stun.example:3478" in before
    again, repeated = deploy(tmp_path, stun=stun)
    assert again.returncode == 0, again.stdout + again.stderr
    assert repeated == ["config -q", prefix + "pull", "down --remove-orphans", prefix + "up -d"]
    assert (tmp_path / ".env").read_bytes() == before
