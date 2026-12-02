use std::{fs, path::Path};

fn main() {
    // Official Windows builds carry the exact tested backend revision. Source archives
    // built outside CI retain a known public revision when no override is provided.
    println!("cargo:rerun-if-env-changed=EASY_VIBE_BACKEND_REV");
    let revision = std::env::var("EASY_VIBE_BACKEND_REV")
        .unwrap_or_else(|_| "09124fb01a388d221650709d32cfd5e2abc2d6d4".into());
    assert!(revision.len() == 40 && revision.bytes().all(|byte| byte.is_ascii_hexdigit()),
        "EASY_VIBE_BACKEND_REV must be a full Git commit SHA");
    println!("cargo:rustc-env=EASY_VIBE_BACKEND_COMMIT={revision}");
    let destination = Path::new("ui/vendor");
    fs::create_dir_all(destination).expect("create desktop vendor directory");
    for name in ["xterm.min.js", "xterm.min.css", "addon-fit.min.js", "XTERM-LICENSE.txt", "lucide.min.js", "lucide-LICENSE.txt"] {
        let source = Path::new("../frontend/vendor").join(name);
        println!("cargo:rerun-if-changed={}", source.display());
        fs::copy(&source, destination.join(name)).expect("copy bundled xterm.js from frontend/vendor");
    }
    let web_style = "../frontend/workspace-design.css";
    println!("cargo:rerun-if-changed={web_style}");
    fs::copy(web_style, destination.join("web-workspace.css")).expect("bundle web workspace theme");
    tauri_build::build();
}
