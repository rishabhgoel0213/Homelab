{
  macbookPackages,
  ...
}:

{
  config = {
    environment.systemPackages = [
      macbookPackages.ardia
    ];

    # Sparkle reads NSUserDefaults for the app's CFBundleIdentifier
    # (com.ardia.browser). Disable automatic self-updates outside Ardia.app so
    # the Nix-managed bundle stays immutable and its vendor signature remains
    # intact.
    system.defaults.CustomSystemPreferences."/Library/Preferences/com.ardia.browser" = {
      SUEnableAutomaticChecks = false;
      SUAutomaticallyUpdate = false;
    };
  };
}
