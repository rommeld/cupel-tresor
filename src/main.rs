fn main() {
    let mut command =
        std::process::Command::new(concat!(env!("CARGO_MANIFEST_DIR"), "/cupel-tresor"));
    command.args(std::env::args_os().skip(1));
    #[cfg(unix)]
    {
        use std::os::unix::process::CommandExt;
        let _ = command.exec();
    }
    #[cfg(not(unix))]
    {
        if let Ok(status) = command.status() {
            std::process::exit(status.code().unwrap_or(1));
        }
    }
    eprintln!("Cannot start cupel-tresor. Check the checkout and Python 3.11+ on PATH.");
    std::process::exit(1);
}
