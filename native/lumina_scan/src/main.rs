use std::{
    collections::HashMap,
    io::{self, BufRead, BufReader, BufWriter, Read, Write},
    sync::{Arc, Mutex},
    thread,
};

use lumina_scan::{
    control::StopControl,
    errors::ScanError,
    protocol::{ErrorEvent, InputCommand, ScanEvent},
    scanner::{scan_image, StreamScan},
};

type SharedWriter = Arc<Mutex<BufWriter<io::Stdout>>>;
/// Largest block accepted in a stream; a bigger length means a broken caller.
const MAX_STREAM_BLOCK: usize = 256 * 1024 * 1024;

type ActiveScans = Arc<Mutex<HashMap<String, StopControl>>>;

fn main() {
    let stdout = Arc::new(Mutex::new(BufWriter::new(io::stdout())));
    let active: ActiveScans = Arc::new(Mutex::new(HashMap::new()));
    let mut stdin = BufReader::with_capacity(1 << 20, io::stdin().lock());
    let mut streams: HashMap<String, StreamScan> = HashMap::new();
    let mut line = Vec::<u8>::new();
    let mut block = Vec::<u8>::new();

    loop {
        line.clear();
        match stdin.read_until(b'\n', &mut line) {
            Ok(0) => break,
            Ok(_) => {}
            Err(err) => {
                emit_error(&stdout, "", "stdin_read_failed", &err.to_string());
                break;
            }
        }

        if line.iter().all(u8::is_ascii_whitespace) {
            continue;
        }

        let command: InputCommand = match serde_json::from_slice(&line) {
            Ok(command) => command,
            Err(err) => {
                emit_error(&stdout, "", "invalid_json", &err.to_string());
                continue;
            }
        };

        match command {
            InputCommand::Scan(scan) => {
                let request_id = scan.request_id.clone();
                let control = StopControl::new();
                {
                    let mut active_guard = active.lock().expect("active scan mutex poisoned");
                    if active_guard.contains_key(&request_id) {
                        emit_error(
                            &stdout,
                            &request_id,
                            "duplicate_request",
                            "a scan with this request_id is already active",
                        );
                        continue;
                    }
                    active_guard.insert(request_id.clone(), control.clone());
                }

                let writer = stdout.clone();
                let active_scans = active.clone();
                thread::spawn(move || {
                    let result = scan_image(scan, control, |event| write_event(&writer, &event));
                    if let Err(err) = result {
                        emit_error(&writer, &request_id, error_code(&err), &err.to_string());
                    }
                    active_scans
                        .lock()
                        .expect("active scan mutex poisoned")
                        .remove(&request_id);
                });
            }
            InputCommand::StreamOpen(open) => {
                let request_id = open.request_id.clone();
                match StreamScan::open(open) {
                    Ok(scan) => {
                        streams.insert(request_id, scan);
                    }
                    Err(err) => {
                        emit_error(&stdout, &request_id, error_code(&err), &err.to_string())
                    }
                }
            }
            InputCommand::StreamData(data) => {
                if data.length > MAX_STREAM_BLOCK {
                    emit_error(
                        &stdout,
                        &data.request_id,
                        "block_too_large",
                        "stream block exceeds 256 MiB",
                    );
                    break; // the raw bytes that follow cannot be told from commands
                }
                block.resize(data.length, 0);
                if let Err(err) = stdin.read_exact(&mut block) {
                    emit_error(
                        &stdout,
                        &data.request_id,
                        "stdin_read_failed",
                        &err.to_string(),
                    );
                    break;
                }
                match streams.get_mut(&data.request_id) {
                    Some(scan) => {
                        let result = scan.block(data.offset, &block, &mut |event| {
                            write_event(&stdout, &event)
                        });
                        if let Err(err) = result {
                            emit_error(
                                &stdout,
                                &data.request_id,
                                error_code(&err),
                                &err.to_string(),
                            );
                            streams.remove(&data.request_id);
                        }
                    }
                    None => emit_error(
                        &stdout,
                        &data.request_id,
                        "unknown_request",
                        "no open stream for this request_id",
                    ),
                }
            }
            InputCommand::StreamClose(close) => match streams.remove(&close.request_id) {
                Some(scan) => {
                    let _ = write_event(&stdout, &scan.finish());
                }
                None => emit_error(
                    &stdout,
                    &close.request_id,
                    "unknown_request",
                    "no open stream for this request_id",
                ),
            },
            InputCommand::Stop(stop) => {
                let maybe_control = active
                    .lock()
                    .expect("active scan mutex poisoned")
                    .get(&stop.request_id)
                    .cloned();

                match maybe_control {
                    Some(control) => control.stop(),
                    None => emit_error(
                        &stdout,
                        &stop.request_id,
                        "unknown_request",
                        "no active scan exists for this request_id",
                    ),
                }
            }
        }
    }
}

fn write_event(writer: &SharedWriter, event: &ScanEvent) -> Result<(), ScanError> {
    let mut guard = writer
        .lock()
        .map_err(|_| ScanError::Emit("stdout mutex poisoned".to_string()))?;
    serde_json::to_writer(&mut *guard, event).map_err(|err| ScanError::Emit(err.to_string()))?;
    guard
        .write_all(b"\n")
        .map_err(|err| ScanError::Emit(err.to_string()))?;
    guard
        .flush()
        .map_err(|err| ScanError::Emit(err.to_string()))?;
    Ok(())
}

fn emit_error(writer: &SharedWriter, request_id: &str, code: &str, message: &str) {
    let event = ScanEvent::Error(ErrorEvent {
        request_id: request_id.to_string(),
        code: code.to_string(),
        message: message.to_string(),
    });
    let _ = write_event(writer, &event);
}

fn error_code(err: &ScanError) -> &'static str {
    match err {
        ScanError::UnsupportedSource(_) => "unsupported_source",
        ScanError::EmptySignatures => "empty_signatures",
        ScanError::InvalidSignatureHex { .. } => "invalid_signature_hex",
        ScanError::EmptySignature { .. } => "empty_signature",
        ScanError::SignatureTooLong { .. } => "signature_too_long",
        ScanError::MatcherBuild(_) => "matcher_build_failed",
        ScanError::OpenImage { .. } => "open_failed",
        ScanError::Read { .. } => "read_failed",
        ScanError::Emit(_) => "emit_failed",
    }
}
