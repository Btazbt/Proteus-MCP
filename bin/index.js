#!/usr/bin/env node

const { spawn, spawnSync } = require("node:child_process");

function findPython() {
  const candidates = process.platform === "win32"
    ? ["python", "py"]
    : ["python3", "python"];

  for (const command of candidates) {
    const result = spawnSync(command, ["-c", "import sys; print(sys.executable)"], {
      encoding: "utf8",
      windowsHide: true,
    });
    if (result.status === 0) return command;
  }
  return null;
}

const python = findPython();
if (!python) {
  console.error("Proteus-MCP requires Python 3.8+ in PATH.");
  process.exit(1);
}

const env = { ...process.env };
const packageRoot = require("node:path").resolve(__dirname, "..");
env.PYTHONPATH = [packageRoot, env.PYTHONPATH].filter(Boolean).join(require("node:path").delimiter);

const child = spawn(python, ["-m", "proteus_mcp"], {
  stdio: "inherit",
  windowsHide: true,
  env,
});

child.on("error", (error) => {
  console.error(`Could not start Python: ${error.message}`);
  process.exit(1);
});

child.on("exit", (code, signal) => {
  if (signal) process.kill(process.pid, signal);
  else process.exit(code ?? 1);
});
