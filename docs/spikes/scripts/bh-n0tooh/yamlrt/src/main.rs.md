# `yamlrt/src/main.rs` (bh-n0tooh spike prototype source)

Stored as markdown because the native impact map owns only `.py`, `.md` and `.json`;
`materialize.py` extracts the fenced block.

```rust
//! bh-n0tooh spike: apply one bh-config-shaped edit with a candidate Rust YAML editor.
//!
//! Usage: `yamlrt <engine> <input.yaml> <edit.json>`, writing the edited document to stdout.
//! Engines: `yaml-edit`, `nondestructive`, `yamlpatch`. The edit is a JSON object
//! `{"op": "noop"|"set"|"append"|"delete", "path": ["a", 0, "b"], "value": <scalar>}` with the
//! semantics of `bh config set` / `unset` (`config_edit._set_in` / `_unset_in`): `set` creates
//! missing intermediate mappings, `delete` prunes parents left empty. Errors exit 2.

use std::process::ExitCode;

use serde_json::Value as Json;

#[derive(Clone, Debug)]
enum Seg {
    Key(String),
    Index(usize),
}

struct Edit {
    op: String,
    path: Vec<Seg>,
    value: Json,
}

fn parse_edit(text: &str) -> Result<Edit, String> {
    let json: Json = serde_json::from_str(text).map_err(|e| format!("edit json: {e}"))?;
    let op = json["op"].as_str().ok_or("edit.op missing")?.to_string();
    let mut path = Vec::new();
    for seg in json["path"].as_array().cloned().unwrap_or_default() {
        match seg {
            Json::String(s) => path.push(Seg::Key(s)),
            Json::Number(n) => path.push(Seg::Index(n.as_u64().ok_or("bad index")? as usize)),
            other => return Err(format!("bad path segment {other}")),
        }
    }
    Ok(Edit { op, path, value: json.get("value").cloned().unwrap_or(Json::Null) })
}

fn main() -> ExitCode {
    let args: Vec<String> = std::env::args().collect();
    if args.len() != 4 {
        eprintln!("usage: yamlrt <engine> <input.yaml> <edit.json>");
        return ExitCode::from(2);
    }
    let run = || -> Result<String, String> {
        let input = std::fs::read_to_string(&args[2]).map_err(|e| e.to_string())?;
        let edit = parse_edit(&std::fs::read_to_string(&args[3]).map_err(|e| e.to_string())?)?;
        match args[1].as_str() {
            "yaml-edit" => with_yaml_edit::apply(&input, &edit),
            "nondestructive" => with_nondestructive::apply(&input, &edit),
            "yamlpatch" => with_yamlpatch::apply(&input, &edit),
            other => Err(format!("unknown engine {other}")),
        }
    };
    match run() {
        Ok(out) => {
            print!("{out}");
            ExitCode::SUCCESS
        }
        Err(err) => {
            eprintln!("yamlrt: {err}");
            ExitCode::from(2)
        }
    }
}

mod with_yaml_edit {
    use super::{Edit, Json, Seg};
    use std::str::FromStr;
    use yaml_edit::path::YamlPath;
    use yaml_edit::Document;

    fn path_string(path: &[Seg]) -> String {
        let mut out = String::new();
        for seg in path {
            match seg {
                Seg::Key(k) => {
                    if !out.is_empty() {
                        out.push('.');
                    }
                    out.push_str(&k.replace('.', "\\."));
                }
                Seg::Index(i) => out.push_str(&format!("[{i}]")),
            }
        }
        out
    }

    pub fn apply(input: &str, edit: &Edit) -> Result<String, String> {
        let doc = Document::from_str(input).map_err(|e| e.to_string())?;
        let path = path_string(&edit.path);
        match edit.op.as_str() {
            "noop" => {}
            "set" => {
                let r = match &edit.value {
                    Json::Bool(b) => doc.try_set_path(&path, *b),
                    Json::Number(n) => doc.try_set_path(&path, n.as_i64().ok_or("non-int")?),
                    Json::String(s) => doc.try_set_path(&path, s.as_str()),
                    other => return Err(format!("unsupported value {other}")),
                };
                r.map_err(|e| e.to_string())?;
            }
            "append" => {
                let node = doc.try_get_path(&path).map_err(|e| e.to_string())?;
                let seq = node.as_sequence().ok_or("append target is not a sequence")?;
                seq.push(edit.value.as_str().ok_or("append value must be a string")?);
            }
            "delete" => {
                doc.try_remove_path(&path).map_err(|e| e.to_string())?;
                // bh prunes ancestors left empty (config_edit._unset_in).
                for depth in (1..edit.path.len()).rev() {
                    let parent = path_string(&edit.path[..depth]);
                    let empty = doc
                        .try_get_path(&parent)
                        .ok()
                        .and_then(|n| n.as_mapping().map(|m| m.is_empty()))
                        .unwrap_or(false);
                    if !empty {
                        break;
                    }
                    doc.try_remove_path(&parent).map_err(|e| e.to_string())?;
                }
            }
            other => return Err(format!("unknown op {other}")),
        }
        Ok(doc.to_string())
    }
}

mod with_nondestructive {
    use super::{Edit, Json, Seg};
    use nondestructive::yaml::{self, MappingMut, Separator, ValueMut};

    fn set_leaf(mut value: ValueMut<'_>, v: &Json) -> Result<(), String> {
        match v {
            Json::Bool(b) => value.set_bool(*b),
            Json::Number(n) => value.set_i64(n.as_i64().ok_or("non-int")?),
            Json::String(s) => value.set_string(s.as_str()),
            other => return Err(format!("unsupported value {other}")),
        }
        Ok(())
    }

    fn insert_leaf(map: &mut MappingMut<'_>, key: &str, v: &Json) -> Result<(), String> {
        match v {
            Json::Bool(b) => map.insert_bool(key, *b),
            Json::Number(n) => map.insert_i64(key, n.as_i64().ok_or("non-int")?),
            Json::String(s) => map.insert_string(key, s.as_str()),
            other => return Err(format!("unsupported value {other}")),
        }
        Ok(())
    }

    /// Walk `path` from `value`, creating mappings when `create`; return the node at the end.
    fn walk<'a>(mut value: ValueMut<'a>, path: &[Seg], create: bool) -> Result<ValueMut<'a>, String> {
        for seg in path {
            value = match seg {
                Seg::Index(i) => value
                    .into_sequence_mut()
                    .ok_or("index into a non-sequence")?
                    .get_into_mut(*i)
                    .ok_or("index out of range")?,
                Seg::Key(k) => {
                    let mut map = value.into_mapping_mut().ok_or("descend into a scalar")?;
                    if !map.as_ref().contains_key(k.as_str()) {
                        if !create {
                            return Err(format!("{k} not found"));
                        }
                        let _ = map.insert(k.as_str(), Separator::Auto).make_mapping();
                    }
                    map.get_into_mut(k.as_str()).ok_or("vanished")?
                }
            };
        }
        Ok(value)
    }

    pub fn apply(input: &str, edit: &Edit) -> Result<String, String> {
        let mut doc = yaml::from_slice(input).map_err(|e| e.to_string())?;
        let (last, parents) = edit.path.split_last().map_or((None, &[][..]), |(l, p)| (Some(l), p));
        match edit.op.as_str() {
            "noop" => {}
            "set" => {
                let parent = walk(doc.as_mut(), parents, true)?;
                let Some(Seg::Key(leaf)) = last else { return Err("set needs a key leaf".into()) };
                let mut map = parent.into_mapping_mut().ok_or("parent is not a mapping")?;
                if map.as_ref().contains_key(leaf.as_str()) {
                    set_leaf(map.get_into_mut(leaf.as_str()).ok_or("vanished")?, &edit.value)?;
                } else {
                    insert_leaf(&mut map, leaf, &edit.value)?;
                }
            }
            "append" => {
                let node = walk(doc.as_mut(), &edit.path, false)?;
                let mut seq = node.into_sequence_mut().ok_or("not a sequence")?;
                seq.push_string(edit.value.as_str().ok_or("append value must be a string")?);
            }
            "delete" => {
                for depth in (0..edit.path.len()).rev() {
                    let Seg::Key(key) = &edit.path[depth] else { return Err("delete by index".into()) };
                    let parent = walk(doc.as_mut(), &edit.path[..depth], false)?;
                    let mut map = parent.into_mapping_mut().ok_or("parent is not a mapping")?;
                    let removing_leaf = depth + 1 == edit.path.len();
                    let empty = map
                        .as_ref()
                        .get(key.as_str())
                        .and_then(|v| v.as_mapping().map(|m| m.is_empty()))
                        .unwrap_or(false);
                    if !removing_leaf && !empty {
                        break;
                    }
                    if !map.remove(key.as_str()) {
                        return Err(format!("{key} not found"));
                    }
                }
            }
            other => return Err(format!("unknown op {other}")),
        }
        Ok(doc.to_string())
    }
}

mod with_yamlpatch {
    use super::{Edit, Json, Seg};
    use yamlpatch::{apply_yaml_patches, Op, Patch};
    use yamlpath::{Component, Document, Route};

    fn route(path: &[Seg]) -> Route<'static> {
        Route::from(
            path.iter()
                .map(|s| match s {
                    Seg::Key(k) => Component::Key(k.clone().into()),
                    Seg::Index(i) => Component::Index(*i),
                })
                .collect::<Vec<_>>(),
        )
    }

    fn to_yaml(v: &Json) -> Result<yaml_serde::Value, String> {
        yaml_serde::to_value(v).map_err(|e| e.to_string())
    }

    /// The parsed value at `path`, or None when absent.
    fn lookup<'v>(mut node: &'v yaml_serde::Value, path: &[Seg]) -> Option<&'v yaml_serde::Value> {
        for seg in path {
            node = match seg {
                Seg::Key(k) => node.as_mapping()?.get(k.as_str())?,
                Seg::Index(i) => node.as_sequence()?.get(*i)?,
            };
        }
        Some(node)
    }

    pub fn apply(input: &str, edit: &Edit) -> Result<String, String> {
        let doc = Document::new(input).map_err(|e| e.to_string())?;
        let data: yaml_serde::Value = yaml_serde::from_str(input).map_err(|e| e.to_string())?;
        let mut patches: Vec<Patch<'static>> = Vec::new();
        match edit.op.as_str() {
            "noop" => return Ok(doc.source().to_string()),
            "set" => {
                if lookup(&data, &edit.path).is_some() {
                    patches.push(Patch { route: route(&edit.path), operation: Op::Replace(to_yaml(&edit.value)?) });
                } else {
                    // Find the deepest existing ancestor, then Add the missing subtree under it.
                    let mut depth = edit.path.len() - 1;
                    while depth > 0 && lookup(&data, &edit.path[..depth]).is_none() {
                        depth -= 1;
                    }
                    let mut value = edit.value.clone();
                    for seg in edit.path[depth + 1..].iter().rev() {
                        let Seg::Key(k) = seg else { return Err("cannot create an index".into()) };
                        value = serde_json::json!({ k.clone(): value });
                    }
                    let Seg::Key(key) = &edit.path[depth] else { return Err("cannot add an index".into()) };
                    patches.push(Patch {
                        route: route(&edit.path[..depth]),
                        operation: Op::Add { key: key.clone(), value: to_yaml(&value)? },
                    });
                }
            }
            "append" => patches.push(Patch {
                route: route(&edit.path),
                operation: Op::Append { value: to_yaml(&edit.value)? },
            }),
            "delete" => {
                // Remove the leaf, then every ancestor whose only key is on the removed path.
                let mut depth = edit.path.len();
                while depth > 1 {
                    let parent = lookup(&data, &edit.path[..depth - 1]);
                    let only_child = parent.and_then(|p| p.as_mapping()).map(|m| m.len() == 1).unwrap_or(false);
                    if !only_child {
                        break;
                    }
                    depth -= 1;
                }
                patches.push(Patch { route: route(&edit.path[..depth]), operation: Op::Remove });
            }
            other => return Err(format!("unknown op {other}")),
        }
        let out = apply_yaml_patches(&doc, &patches).map_err(|e| e.to_string())?;
        Ok(out.source().to_string())
    }
}
```
