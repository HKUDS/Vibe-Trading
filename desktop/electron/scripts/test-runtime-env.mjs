import assert from "node:assert/strict";

import { desktopParentDeathSmokeFile, desktopTestUserData } from "../dist/runtime-env.js";

const env = {
  VIBE_TRADING_DESKTOP_TEST_USER_DATA: "/tmp/vibe-trading-user-data",
  VIBE_TRADING_DESKTOP_PARENT_DEATH_SMOKE_FILE: "/tmp/vibe-trading-smoke.json",
};

assert.equal(desktopTestUserData(env, false), env.VIBE_TRADING_DESKTOP_TEST_USER_DATA);
assert.equal(desktopParentDeathSmokeFile(env, false), env.VIBE_TRADING_DESKTOP_PARENT_DEATH_SMOKE_FILE);
assert.equal(desktopTestUserData(env, true), undefined);
assert.equal(desktopParentDeathSmokeFile(env, true), undefined);

console.log(JSON.stringify({
  packagedOverridesIgnored: true,
  unpackagedOverridesAccepted: true,
}, null, 2));
