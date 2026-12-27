//! Optional OS login autostart toggle (HKCU Run key on Windows).

use std::path::Path;

#[cfg(windows)]
const RUN_SUBKEY: &str = r"Software\Microsoft\Windows\CurrentVersion\Run";
#[cfg(windows)]
const VALUE_NAME: &str = "QK80Live";

#[cfg(windows)]
pub fn is_autostart_enabled() -> bool {
    use winreg::enums::HKEY_CURRENT_USER;
    use winreg::RegKey;

    let hkcu = RegKey::predef(HKEY_CURRENT_USER);
    let Ok(key) = hkcu.open_subkey(RUN_SUBKEY) else {
        return false;
    };
    key.get_value::<String, _>(VALUE_NAME).is_ok()
}

#[cfg(windows)]
pub fn set_autostart_enabled(enabled: bool, app_exe: &Path) -> anyhow::Result<()> {
    use winreg::enums::HKEY_CURRENT_USER;
    use winreg::RegKey;

    let hkcu = RegKey::predef(HKEY_CURRENT_USER);
    let (key, _) = hkcu.create_subkey(RUN_SUBKEY)?;
    if enabled {
        let cmd = format!("\"{}\" --tray", app_exe.display());
        key.set_value(VALUE_NAME, &cmd)?;
    } else {
        let _ = key.delete_value(VALUE_NAME);
    }
    Ok(())
}

#[cfg(not(windows))]
pub fn is_autostart_enabled() -> bool {
    false
}

#[cfg(not(windows))]
pub fn set_autostart_enabled(_enabled: bool, _app_exe: &Path) -> anyhow::Result<()> {
    anyhow::bail!("Automatic startup registration is currently implemented for Windows only.")
}
