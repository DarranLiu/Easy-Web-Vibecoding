use std::{fs, path::Path};

fn main() {
    let destination = Path::new("ui/vendor");
    fs::create_dir_all(destination).expect("create desktop vendor directory");
    for name in ["xterm.min.js", "xterm.min.css", "addon-fit.min.js", "XTERM-LICENSE.txt", "lucide.min.js", "lucide-LICENSE.txt"] {
        let source = Path::new("../frontend/vendor").join(name);
        println!("cargo:rerun-if-changed={}", source.display());
        fs::copy(&source, destination.join(name)).expect("copy bundled xterm.js from frontend/vendor");
    }
    tauri_build::build();
}
