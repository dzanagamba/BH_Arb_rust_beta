use bh_arb_core::pipeline::{self, PipelineInput};
use std::io::{self, BufWriter, Read, Write};
use std::path::PathBuf;
use std::time::Instant;

/// The release binary is one long, allocation-heavy pass over a multi-megabyte
/// envelope; mimalloc keeps the many small name/market allocations cheaper than
/// the system allocator does.  Only the binary opts in, so the library and its
/// tests keep the default allocator.
#[global_allocator]
static GLOBAL: mimalloc::MiMalloc = mimalloc::MiMalloc;

/// One MiB is large enough that the canonical output (tens of megabytes) does
/// not line-buffer a syscall per write; `StdoutLock` alone is line-buffered.
const STDOUT_BUFFER_BYTES: usize = 1 << 20;

fn main() {
    let mut root = PathBuf::from(env!("CARGO_MANIFEST_DIR"));
    let mut args = std::env::args().skip(1);
    while let Some(arg) = args.next() {
        match arg.as_str() {
            "--root" => {
                let Some(value) = args.next() else {
                    eprintln!("--root needs a path");
                    std::process::exit(2);
                };
                root = PathBuf::from(value);
            }
            "--help" | "-h" => {
                println!("Usage: bh-arb-rust [--root REPO_ROOT] < input.json > output.json");
                return;
            }
            other => {
                eprintln!("unknown argument: {other}");
                std::process::exit(2);
            }
        }
    }
    // Read the envelope once, then parse from the slice: `from_reader` asks the
    // deserializer to fill small buffers from stdin, which costs more than one
    // read of the same bytes and the same `float_roundtrip` parser.
    let mut input_bytes = Vec::new();
    let parse_started = Instant::now();
    if let Err(error) = io::stdin().lock().read_to_end(&mut input_bytes) {
        eprintln!("read input: {error}");
        std::process::exit(2);
    }
    let mut input: PipelineInput = match serde_json::from_slice(&input_bytes) {
        Ok(input) => input,
        Err(error) => {
            eprintln!("invalid input: {error}");
            std::process::exit(2);
        }
    };
    drop(input_bytes);
    let parse_ms = parse_started.elapsed().as_secs_f64() * 1000.0;
    input.parse_ms = Some(parse_ms);
    match pipeline::run(input, &root) {
        Ok(output) => {
            let stdout = io::stdout();
            let mut writer = BufWriter::with_capacity(STDOUT_BUFFER_BYTES, stdout.lock());
            let write_started = Instant::now();
            if let Err(error) = serde_json::to_writer(&mut writer, &output) {
                eprintln!("write output: {error}");
                std::process::exit(2);
            }
            if let Err(error) = writer.flush() {
                eprintln!("write output: {error}");
                std::process::exit(2);
            }
            // The wire write happens after the product exists, so its clock
            // cannot ride inside the product's own `timings`; the benchmark
            // reads it from stderr like the core reports its phases on stdout.
            eprintln!(
                "wire_ms={:.3}",
                write_started.elapsed().as_secs_f64() * 1000.0
            );
        }
        Err(error) => {
            eprintln!("pipeline failed: {error}");
            std::process::exit(1);
        }
    }
}
