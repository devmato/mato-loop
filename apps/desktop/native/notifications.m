#import <UserNotifications/UserNotifications.h>
#include <node_api.h>

// Run in the main app, not a helper with a different notification identity.
static void deliver(napi_env env, napi_value callback, void *context, void *data) {
  if (!env) return;
  napi_value status, receiver;
  napi_create_string_utf8(env, data, NAPI_AUTO_LENGTH, &status);
  napi_get_undefined(env, &receiver);
  napi_call_function(env, receiver, callback, 1, &status, NULL);
}

static napi_value query(napi_env env, napi_callback_info info) {
  size_t count = 2;
  napi_value args[2], name;
  bool request = false;
  napi_get_cb_info(env, info, &count, args, NULL, NULL);
  napi_create_string_utf8(env, "notificationSettings", NAPI_AUTO_LENGTH, &name);
  napi_threadsafe_function reply;
  if (count != 2 || napi_get_value_bool(env, args[0], &request) != napi_ok ||
      napi_create_threadsafe_function(env, args[1], NULL, name, 1, 1, NULL, NULL,
                                      NULL, deliver, &reply) != napi_ok) {
    napi_throw_error(env, NULL, "Cannot query notification settings");
    return NULL;
  }
  void (^finish)(const char *) = ^(const char *state) {
    napi_call_threadsafe_function(reply, (void *)state, napi_tsfn_nonblocking);
    napi_release_threadsafe_function(reply, napi_tsfn_release);
  };
  UNUserNotificationCenter *center = UNUserNotificationCenter.currentNotificationCenter;
  void (^readSettings)(void) = ^{
    [center getNotificationSettingsWithCompletionHandler:^(UNNotificationSettings *settings) {
      switch (settings.authorizationStatus) {
        case UNAuthorizationStatusNotDetermined: finish("prompt"); break;
        case UNAuthorizationStatusDenied: finish("denied"); break;
        case UNAuthorizationStatusProvisional: finish("quiet"); break;
        case UNAuthorizationStatusAuthorized:
          finish(settings.alertSetting == UNNotificationSettingEnabled ? "granted" : "quiet");
          break;
        default: finish("unknown");
      }
    }];
  };
  if (!request) readSettings();
  else [center requestAuthorizationWithOptions:UNAuthorizationOptionAlert | UNAuthorizationOptionSound | UNAuthorizationOptionBadge
                            completionHandler:^(BOOL granted, NSError *error) {
    if (error) finish("unknown");
    else readSettings();
  }];
  return NULL;
}

NAPI_MODULE_INIT() {
  napi_value fn;
  napi_create_function(env, "query", NAPI_AUTO_LENGTH, query, NULL, &fn);
  return fn;
}
