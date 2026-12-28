use std::io::Write;
use std::process::{Command, Stdio};

fn check(requests: &[u8], replies: &[u8], code: i32) {
    let mut child = Command::new(env!("CARGO_BIN_EXE_blusil-core"))
        .env_clear()
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()
        .unwrap();
    child.stdin.take().unwrap().write_all(requests).unwrap();
    let output = child.wait_with_output().unwrap();
    assert_eq!(output.status.code(), Some(code));
    assert_eq!(output.stdout, replies);
}

#[test]
fn retry_releases_dependents_only_after_success() {
    check(
        b"V1 INIT 2 - 0 0\nV1 NEXT\nV1 DONE 0:1 R\nV1 NEXT\nV1 DONE 0:2 S\n\
          V1 NEXT\nV1 DONE 2:1 S\nV1 DONE 1:1 S\nV1 NEXT\nV1 STOP\n",
        b"V1 OK\nV1 RUN 0:1\nV1 OK\nV1 RUN 0:2\nV1 OK\n\
          V1 RUN 1:1 2:1\nV1 OK\nV1 OK\nV1 END S S S\nV1 BYE\n",
        0,
    );
}

#[test]
fn malformed_and_truncated_frames_fail_closed() {
    check(b"V1 INIT 1 1 0\n", b"V1 ERROR\n", 2);
    check(b"V1 INIT 1 -\nV1 NEXT", b"V1 OK\nV1 ERROR\n", 2);
    check(&[b'A'; 2048], b"V1 ERROR\n", 2);
}
