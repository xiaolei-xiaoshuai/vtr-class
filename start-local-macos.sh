#!/usr/bin/env bash
# 本机（macOS）一键启动：VTR 后端 8080 + agent-service 8100 + 前端 3000。
#
# 用法：
#   ./start-local-macos.sh           # 三个都启动（已在跑的跳过）
#   ./start-local-macos.sh restart   # 先停再启
#   ./start-local-macos.sh agent     # 只启 agent-service
#
# AI Key 只放在 config/ai.env（已在 .gitignore 里），本脚本启动时读取，
# 不写进代码、不进版本库、不打印到终端。
set -uo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
ENV_FILE="$ROOT/config/ai.env"
JAVA_HOME_DEFAULT="/Users/Admin/Library/Java/JavaVirtualMachines/jdk-17.0.20.1+1/Contents/Home"
LOG_DIR="$ROOT/logs"

if [ -f "$ENV_FILE" ]; then
  set -a
  # shellcheck disable=SC1090
  . "$ENV_FILE"
  set +a
  echo "[env] 已加载 config/ai.env（AI Key 不显示）"
else
  echo "[env] 没有 config/ai.env，AI 接口将不可用（其余功能照常）"
fi
export JAVA_HOME="${JAVA_HOME:-$JAVA_HOME_DEFAULT}"
mkdir -p "$LOG_DIR"

port_busy() { lsof -nP -iTCP:"$1" -sTCP:LISTEN >/dev/null 2>&1; }

stop_port() {
  local port="$1"
  local pids
  pids="$(lsof -nP -iTCP:"$port" -sTCP:LISTEN -t 2>/dev/null || true)"
  [ -n "$pids" ] && kill $pids 2>/dev/null && sleep 2
}

start_backend() {
  if port_busy 8080; then echo "[8080] 已在运行，跳过"; return; fi
  echo "[8080] 启动 VTR 后端…"
  cd "$ROOT/virtual-teaching-room/vtr-backend" || return
  if [ -f /tmp/vtr-cp-all.txt ]; then
    nohup "$JAVA_HOME/bin/java" -XX:TieredStopAtLevel=1 \
      -cp "target/classes:$(cat /tmp/vtr-cp-all.txt)" \
      com.vtr.VtrBackendApplication > "$LOG_DIR/vtr-backend.log" 2>&1 &
  else
    # 没有导出的 classpath 时走 Maven（首次会慢一些）
    nohup ./mvnw -q -DskipTests spring-boot:run > "$LOG_DIR/vtr-backend.log" 2>&1 &
  fi
  cd "$ROOT" || return
}

start_agent() {
  if port_busy 8100; then echo "[8100] 已在运行，跳过"; return; fi
  echo "[8100] 启动 agent-service…"
  (cd "$ROOT/agent-service" \
    && nohup .venv/bin/python -m uvicorn app.main:app --port 8100 > "$LOG_DIR/vtr-agent.log" 2>&1 &)
}

start_frontend() {
  if port_busy 3000; then echo "[3000] 已在运行，跳过"; return; fi
  echo "[3000] 启动前端…"
  (cd "$ROOT/virtual-teaching-room/vtr-frontend/virtual-teaching-frontend" \
    && nohup npm run dev > "$LOG_DIR/vtr-frontend.log" 2>&1 &)
}

case "${1:-all}" in
  restart)
    stop_port 8080; stop_port 8100; stop_port 3000
    start_backend; start_agent; start_frontend
    ;;
  backend) start_backend ;;
  agent) start_agent ;;
  frontend) start_frontend ;;
  all) start_backend; start_agent; start_frontend ;;
  *)
    echo "用法：$0 [all|restart|backend|agent|frontend]"
    exit 1
    ;;
esac

echo "[提示] 后端日志 $LOG_DIR/vtr-backend.log；agent 日志 $LOG_DIR/vtr-agent.log"
echo "[提示] 模型状态：curl -s http://127.0.0.1:8100/health"
