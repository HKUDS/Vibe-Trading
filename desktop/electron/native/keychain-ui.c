// The renderer uses no credentials or authentication cookies. Chromium can
// still request the OS key for its cookie store. Suppress optional UI in
// this process only. No stored items or keychain permissions are changed.
#include <node_api.h>
#include <Security/Security.h>

NAPI_MODULE_INIT() {
    Boolean allowed = true;
    if (SecKeychainSetUserInteractionAllowed(false) != errSecSuccess ||
        SecKeychainGetUserInteractionAllowed(&allowed) != errSecSuccess || allowed) {
        // Never gate application startup on the presence of a login keychain.
        napi_throw_error(env, NULL, "Keychain interaction control unavailable");
    }
    return exports;
}
