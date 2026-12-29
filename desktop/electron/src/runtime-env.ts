export function desktopTestUserData(env: NodeJS.ProcessEnv, isPackaged: boolean): string | undefined {
  return isPackaged ? undefined : env.VIBE_TRADING_DESKTOP_TEST_USER_DATA;
}

export function desktopParentDeathSmokeFile(env: NodeJS.ProcessEnv, isPackaged: boolean): string | undefined {
  return isPackaged ? undefined : env.VIBE_TRADING_DESKTOP_PARENT_DEATH_SMOKE_FILE;
}
