// Keep the Electron and supervisor control variables out of the local service.
export function serviceEnvironment(source: NodeJS.ProcessEnv): NodeJS.ProcessEnv {
  const backendEnvironment = { ...source };
  for (const key of [
    "ELECTRON_RUN_AS_NODE",
    "VIBE_TRADING_DESKTOP_PARENT_PID",
    "VIBE_TRADING_DESKTOP_BACKEND_EXECUTABLE",
    "VIBE_TRADING_DESKTOP_BACKEND_ARGUMENTS",
    "VIBE_TRADING_DESKTOP_BACKEND_CWD",
    "VIBE_TRADING_DESKTOP_HISTORY_PIPE",
    "VIBE_TRADING_DESKTOP_ELECTRON_EXECUTABLE",
    "VIBE_TRADING_DESKTOP_LOCALE",
    "VIBE_TRADING_DESKTOP_PARENT_DEATH_SMOKE_FILE",
    "VIBE_TRADING_DESKTOP_TEST_USER_DATA",
  ]) {
    delete backendEnvironment[key];
  }
  return backendEnvironment;
}
