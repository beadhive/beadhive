# `beadsgen/src/bin/gen.rs` (bh-n0tooh spike prototype source)

Stored as markdown because the native impact map owns only `.py`, `.md` and `.json`;
`materialize.py` extracts the fenced block.

```rust
//! Write the progenitor-generated Beads client to stdout (bh-n0tooh spike).
fn main() {
    let text = std::fs::read_to_string("openapi.v0.yaml").expect("spec");
    let spec: openapiv3::OpenAPI = yaml_serde::from_str(&text).expect("OpenAPI 3.0 document");
    let mut settings = progenitor::GenerationSettings::default();
    settings.with_interface(progenitor::InterfaceStyle::Builder).with_tag(progenitor::TagStyle::Merged);
    let generator = progenitor::Generator::build(&settings, &spec).expect("build generator");
    let sdk = generator.generate_sdk();
    eprintln!("dependencies: {}", sdk.to_toml_dependencies().replace('\n', "; "));
    let tokens = sdk.into_stream();
    let file = syn::parse2(tokens).expect("parse generated tokens");
    print!("{}", prettyplease::unparse(&file));
}
```
