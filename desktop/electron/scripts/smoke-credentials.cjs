const assert = require("node:assert/strict");
const { promises: fs } = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { app } = require("electron");
const { SecureCredentialStore } = require("../dist/secure-credentials.js");
const providers = require("../../../agent/src/providers/llm_providers.json");

if (process.platform === "darwin") app.setActivationPolicy("prohibited");
void app.whenReady().then(run).catch(async (error) => {
  console.error(error);
  app.exit(1);
});

async function run() {
  const temporaryRoot = await fs.mkdtemp(
    path.join(os.tmpdir(), "vibe-trading-credentials-"),
  );
  const homeDirectory = path.join(temporaryRoot, "home");
  const userDataDirectory = path.join(temporaryRoot, "user-data");
  const configDirectory = path.join(homeDirectory, ".vibe-trading");
  let exitCode = 0;

  try {
    assert.deepEqual(require("../dist/llm_providers.json"), providers);
    const empty = new SecureCredentialStore({ homeDirectory, userDataDirectory });
    let checks = 0;
    empty.available = () => { checks++; return false; };
    await empty.initialize();
    assert.equal(checks, 0, "an empty vault must not prompt for credentials");
    await assert.rejects(empty.set("OPENAI_API_KEY", "fixture-only"));
    assert.equal(checks, 1);
    assert.deepEqual(empty.environment(), {});
    const names = [...new Set(providers.flatMap((p) => p.api_key_env ? [p.api_key_env] : [])),
      "TUSHARE_TOKEN", "GILDATA_TOKEN", "ANTHROPIC_AUTH_TOKEN"].filter((name) => name !== "ANTHROPIC_API_KEY");
    const expected = Object.fromEntries(names.map((name) => [name, `desktop-smoke-${name}-secret`]));
    await fs.mkdir(configDirectory, { recursive: true });
    await fs.writeFile(
      path.join(configDirectory, ".env"),
      [
        ...names.map((name) => `${name}='${expected[name]}'`),
        "ANTHROPIC_API_KEY=sk-xxx",
        "NON_SECRET_SETTING=preserved",
        "",
      ].join("\n"),
      "utf8",
    );

    const originalText = await fs.readFile(path.join(configDirectory, ".env"), "utf8");
    await assert.rejects(empty.initialize());
    assert.equal(await fs.readFile(path.join(configDirectory, ".env"), "utf8"), originalText);

    const store = new SecureCredentialStore({ homeDirectory, userDataDirectory });
    await store.initialize();

    const initialEnvironment = store.environment();
    assert.deepEqual(initialEnvironment, expected);

    const status = store.status();
    assert.deepEqual(status.configured, [...names].sort());
    assert.deepEqual(status.migrated, names);

    const encryptedFile = await fs.readFile(
      path.join(userDataDirectory, "credentials.v1.json"),
      "utf8",
    );
    const migratedDotenv = await fs.readFile(path.join(configDirectory, ".env"), "utf8");
    for (const [name, secret] of Object.entries(expected)) {
      assert.ok(!encryptedFile.includes(secret), "encrypted file contains a plaintext secret");
      assert.ok(!migratedDotenv.includes(secret), "dotenv contains a migrated secret");
      assert.ok(migratedDotenv.includes(`# ${name} is stored by Vibe-Trading Desktop`));
    }
    assert.match(migratedDotenv, /ANTHROPIC_API_KEY=sk-xxx/u);
    assert.match(migratedDotenv, /NON_SECRET_SETTING=preserved/u);
    // A stale dotenv must not overwrite an existing encrypted credential.
    await fs.appendFile(path.join(configDirectory, ".env"), "OPENAI_API_KEY=stale-secret\n");
    const reloadedStore = new SecureCredentialStore({ homeDirectory, userDataDirectory });
    await reloadedStore.initialize();
    assert.deepEqual(reloadedStore.environment(), expected);
    assert.deepEqual(reloadedStore.status().migrated, []);
    assert.ok(!(await fs.readFile(path.join(configDirectory, ".env"), "utf8")).includes("stale-secret"));

    const credentialPath = path.join(userDataDirectory, "credentials.v1.json");
    const original = await fs.readFile(credentialPath);
    const dotenvPath = path.join(configDirectory, ".env");
    await fs.appendFile(dotenvPath, "OPENAI_API_KEY=migration-backup\n");
    const before = await fs.readFile(dotenvPath);
    const corrupt = JSON.stringify({ version: 1, values: { OPENAI_API_KEY: "corrupt" } });
    await fs.writeFile(credentialPath, corrupt);
    await assert.rejects(new SecureCredentialStore({ homeDirectory, userDataDirectory }).initialize());
    assert.deepEqual(await fs.readFile(dotenvPath), before);
    assert.equal(await fs.readFile(credentialPath, "utf8"), corrupt);
    await fs.writeFile(credentialPath, original);

    for (const name of names) {
      await store.set(name, "desktop-smoke-replacement");
      assert.equal(store.environment()[name], "desktop-smoke-replacement");
      await store.set(name, null);
      assert.equal(store.environment()[name], undefined);
    }
    await assert.rejects(
      store.set("UNSUPPORTED_SECRET", "not-allowed"),
      /This credential key is not supported\./u,
    );

    // The legacy key may already be encrypted when upgrading Desktop.
    await store.set("OPENAI_API_KEY", "desktop-legacy");
    // An endpoint-bound OpenAI key must stay with its original provider.
    await fs.writeFile(dotenvPath, "LANGCHAIN_PROVIDER=openrouter\n");
    const switched = new SecureCredentialStore({ homeDirectory, userDataDirectory });
    await switched.initialize();
    assert.deepEqual(await switched.backendEnvironment({}), {});
    assert.deepEqual(switched.environment(), { OPENAI_API_KEY: "desktop-legacy" });
    // An older encrypted file has no endpoint bindings.
    const older = JSON.parse(await fs.readFile(credentialPath, "utf8"));
    delete older.endpoints;
    await fs.writeFile(credentialPath, JSON.stringify(older));
    await fs.writeFile(dotenvPath, "export LANGCHAIN_PROVIDER='kimi' # provider\nexport OPENAI_API_BASE=https://legacy.invalid/v1 # relay\n");
    const legacy = new SecureCredentialStore({ homeDirectory, userDataDirectory });
    await legacy.initialize();
    assert.deepEqual(legacy.environment(), { MOONSHOT_API_KEY: "desktop-legacy" });
    const rebound = await fs.readFile(dotenvPath, "utf8");
    assert.match(rebound, /MOONSHOT_BASE_URL="https:\/\/legacy.invalid\/v1"/u);
    assert.doesNotMatch(rebound, /OPENAI_API_BASE|desktop-legacy/u);
    const reopened = new SecureCredentialStore({ homeDirectory, userDataDirectory });
    await reopened.initialize();
    assert.deepEqual(reopened.environment(), legacy.environment());

    // Simulate shutdown after the URL write but before the final vault rename.
    const staged = JSON.parse(await fs.readFile(credentialPath, "utf8"));
    staged.pendingProvider = "moonshot";
    staged.values = { OPENAI_API_KEY: staged.values.MOONSHOT_API_KEY };
    await fs.writeFile(credentialPath, JSON.stringify(staged));
    const recovered = new SecureCredentialStore({ homeDirectory, userDataDirectory });
    await recovered.initialize();
    assert.deepEqual(recovered.environment(), legacy.environment());
    assert.equal(JSON.parse(await fs.readFile(credentialPath, "utf8")).pendingProvider, undefined);

    await fs.writeFile(dotenvPath, "LANGCHAIN_PROVIDER=deepseek\nDEEPSEEK_BASE_URL=https://own.invalid/v1\n");
    await recovered.set("OPENAI_API_KEY", "separate");
    const separate = new SecureCredentialStore({ homeDirectory, userDataDirectory });
    await separate.initialize();
    assert.deepEqual(separate.environment(), { OPENAI_API_KEY: "separate", MOONSHOT_API_KEY: "desktop-legacy" });

    // A crash after the settings write but before the IPC update must
    // leave the new service without the key for the previous endpoint.
    assert.deepEqual(await separate.backendEnvironment(), separate.environment());
    await fs.appendFile(dotenvPath, "\nOPENAI_BASE_URL=https://changed.invalid/v1\n");
    const interrupted = new SecureCredentialStore({ homeDirectory, userDataDirectory });
    await interrupted.initialize();
    assert.deepEqual(await interrupted.backendEnvironment(), { MOONSHOT_API_KEY: "desktop-legacy" });
    await interrupted.set("OPENAI_API_KEY", "replacement");
    await fs.appendFile(dotenvPath, "OPENAI_BASE_URL=https://changed.invalid/v1/\n");
    const replaced = new SecureCredentialStore({ homeDirectory, userDataDirectory });
    await replaced.initialize();
    assert.equal((await replaced.backendEnvironment()).OPENAI_API_KEY, "replacement");
    const redirected = await replaced.backendEnvironment({ OPENAI_BASE_URL: "https://other.invalid/v1" });
    assert.equal(redirected.OPENAI_API_KEY, undefined);
    assert.equal((await replaced.backendEnvironment({})).OPENAI_API_KEY, "replacement");
    await replaced.set("OPENAI_API_KEY", "sk-...");
    assert.equal((await replaced.backendEnvironment()).OPENAI_API_KEY, undefined);

    for (const last of ["", "latest"]) {
      const cleanDirectory = path.join(temporaryRoot, "dedicated-" + last);
      await fs.writeFile(dotenvPath, [
        "LANGCHAIN_PROVIDER=deepseek", "DEEPSEEK_API_KEY=",
        "OPENAI_API_KEY=first", "export OPENAI_API_KEY=" + last,
      ].join("\n"));
      for (let reload = 0; reload < 2; reload++) {
        const clean = new SecureCredentialStore({ homeDirectory, userDataDirectory: cleanDirectory });
        await clean.initialize();
        assert.deepEqual(clean.environment(), last ? { OPENAI_API_KEY: last } : {});
        assert.doesNotMatch(await fs.readFile(dotenvPath, "utf8"), /first|latest/u);
      }
    }

    // Overlapping writes must serialise on unique temp files, and one failed
    // write must neither poison later writes nor leave memory ahead of disk.
    await fs.writeFile(dotenvPath, "");
    const concurrentDirectory = path.join(temporaryRoot, "concurrent");
    const concurrent = new SecureCredentialStore({ homeDirectory, userDataDirectory: concurrentDirectory });
    await concurrent.initialize();
    await Promise.all(names.map((name) => concurrent.set(name, `overlap-${name}`)));
    const concurrentReloaded = new SecureCredentialStore({ homeDirectory, userDataDirectory: concurrentDirectory });
    await concurrentReloaded.initialize();
    assert.deepEqual(concurrentReloaded.environment(), Object.fromEntries(names.map((name) => [name, `overlap-${name}`])));
    assert.deepEqual((await fs.readdir(concurrentDirectory)).filter((file) => file.endsWith(".tmp")), []);

    const realRename = fs.rename;
    let failNext = true;
    fs.rename = async (...args) => {
      if (failNext) { failNext = false; throw new Error("simulated rename failure"); }
      return realRename(...args);
    };
    try {
      const results = await Promise.allSettled([
        concurrent.set("OPENAI_API_KEY", "fails"),
        concurrent.set("TUSHARE_TOKEN", "after-failure"),
      ]);
      assert.equal(results[0].status, "rejected");
      assert.equal(results[1].status, "fulfilled");
    } finally {
      fs.rename = realRename;
    }
    assert.equal(concurrent.environment().OPENAI_API_KEY, "overlap-OPENAI_API_KEY");
    const afterFailure = new SecureCredentialStore({ homeDirectory, userDataDirectory: concurrentDirectory });
    await afterFailure.initialize();
    assert.deepEqual(afterFailure.environment(), { ...concurrentReloaded.environment(), TUSHARE_TOKEN: "after-failure" });
    assert.deepEqual((await fs.readdir(concurrentDirectory)).filter((file) => file.endsWith(".tmp")), []);

    // A settings refresh binds endpoints too. Interleave it with a set, in both
    // orders, and fail either rename: the reopened vault must match the last
    // successful write and keep both the saved value and its endpoint.
    await fs.writeFile(dotenvPath, "LANGCHAIN_PROVIDER=openai\n");
    for (const refreshFirst of [true, false]) {
      for (const failedRename of [1, 2]) {
        const label = `refreshFirst=${refreshFirst} failedRename=${failedRename}`;
        const refreshDirectory = path.join(temporaryRoot, `refresh-${refreshFirst}-${failedRename}`);
        const refreshPath = path.join(refreshDirectory, "credentials.v1.json");
        const seed = new SecureCredentialStore({ homeDirectory, userDataDirectory: refreshDirectory });
        await seed.initialize();
        await seed.set("OPENAI_API_KEY", "before");
        // Drop the bindings so the refresh has something to write.
        const unbound = JSON.parse(await fs.readFile(refreshPath, "utf8"));
        delete unbound.endpoints;
        await fs.writeFile(refreshPath, JSON.stringify(unbound));
        const racing = new SecureCredentialStore({ homeDirectory, userDataDirectory: refreshDirectory });
        await racing.initialize();
        let renames = 0;
        let lastWritten = await fs.readFile(refreshPath, "utf8");
        fs.rename = async (from, to) => {
          renames++;
          if (renames === failedRename) throw new Error("simulated rename failure");
          const text = await fs.readFile(from, "utf8");
          await realRename(from, to);
          lastWritten = text;
        };
        const refresh = () => racing.backendEnvironment({});
        const update = () => racing.set("OPENAI_API_KEY", "after");
        let setResult;
        try {
          const results = await Promise.allSettled(refreshFirst ? [refresh(), update()] : [update(), refresh()]);
          setResult = results[refreshFirst ? 1 : 0];
        } finally {
          fs.rename = realRename;
        }
        const reopenedRefresh = new SecureCredentialStore({ homeDirectory, userDataDirectory: refreshDirectory });
        await reopenedRefresh.initialize();
        const saved = JSON.parse(lastWritten);
        assert.deepEqual(reopenedRefresh.values, saved.values, label);
        assert.deepEqual(reopenedRefresh.endpoints, saved.endpoints ?? {}, label);
        assert.deepEqual(racing.values, reopenedRefresh.values, label);
        assert.deepEqual(racing.endpoints, reopenedRefresh.endpoints, label);
        assert.equal(reopenedRefresh.environment().OPENAI_API_KEY,
          setResult.status === "fulfilled" ? "after" : "before", label);
        assert.ok(reopenedRefresh.endpoints.OPENAI_API_KEY, `endpoint binding lost: ${label}`);
      }
    }

    console.log(
      JSON.stringify({
        encryptionAvailable: status.available,
        migrationVerified: true,
        persistenceVerified: true,
        plaintextRemovalVerified: true,
        allowlistVerified: true,
        clearVerified: true,
      }, null, 2),
    );
  } catch (error) {
    console.error(error);
    exitCode = 1;
  } finally {
    await fs.rm(temporaryRoot, { recursive: true, force: true });
  }
  app.exit(exitCode);
}
