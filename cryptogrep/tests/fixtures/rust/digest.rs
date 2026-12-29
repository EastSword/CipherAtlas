use sha2::{Digest, Sha256 as H};
use sm3::Sm3;
fn wrap(x: &[u8]) {
    H::digest(x); // expect: SHA-256 | hash | hash |
    sha2::Sha512::new(); // expect: SHA-512 | hash | |
    Sm3::digest(x); // expect: SM3 | hash | hash |
    let _ = "H::digest(data)";
}
mod other {
    struct H;
    fn unrelated() { H::digest(b"x"); }
}
fn unrelated() { Local::digest(b"x"); }
fn macro_args() {
    assert_eq!(h, sha2::Sha256::digest(b"ok")); // expect: SHA-256 | hash | hash |
    println!("{}", H::digest(b"x")); // expect: SHA-256 | hash | hash |
    stringify!(H::digest(b"x"));
    println!("H::digest(data)");
}
