fn main() {
    println!("cargo:rerun-if-changed=../../assets/icon.ico");
    #[cfg(windows)]
    {
        let ico = std::path::Path::new("../../assets/icon.ico");
        if ico.is_file() {
            let mut res = winresource::WindowsResource::new();
            res.set_icon("../../assets/icon.ico");
            if let Err(e) = res.compile() {
                println!("cargo:warning=Could not embed Windows icon resource: {e}");
            }
        }
    }
}
