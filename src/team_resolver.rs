//! Contradiction checks over accepted team aliases.
//!
//! An alias graph may connect two clubs transitively.  Whenever a scan lists
//! such clubs as opponents, the least-supported edge on a shortest path is
//! revoked and the contradiction is kept as a durable ledger tombstone.
//!
//! The graph is rebuilt after every revocation (a revoked edge changes every
//! later path), so one pass stays cheap: nodes are interned to the position of
//! their first edge, an edge is an index into that list, and components are
//! compared by id instead of by cloned member sets.

use crate::evidence::MappingLedger;
use std::collections::{BTreeMap, BTreeSet, VecDeque};

#[derive(Debug, Clone, PartialEq)]
pub struct AliasEdge {
    pub left: String,
    pub right: String,
    pub confidence: f64,
}

impl AliasEdge {
    pub fn key(&self) -> String {
        format!("{}|{}", self.left, self.right)
    }
}

pub fn accepted_alias_edges(ledger: &MappingLedger) -> Vec<AliasEdge> {
    accepted_alias_edges_at(ledger, crate::evidence::now_epoch())
}

pub fn accepted_alias_edges_at(ledger: &MappingLedger, now: f64) -> Vec<AliasEdge> {
    ledger
        .claims
        .values()
        .filter(|claim| claim.kind == "team_alias" && claim.is_authoritative_at(now))
        .filter_map(|claim| {
            let (left, right) = claim.key.split_once('|')?;
            if left.is_empty() || right.is_empty() || right.contains('|') {
                return None;
            }
            Some(AliasEdge {
                left: left.to_owned(),
                right: right.to_owned(),
                confidence: claim.confidence,
            })
        })
        .collect()
}

/// Node → the edges that touch it.  Nodes are `&str` slices of the edge list,
/// so building the index clones no names beyond the map keys.
fn adjacency(edges: &[AliasEdge]) -> BTreeMap<&str, Vec<usize>> {
    let mut graph: BTreeMap<&str, Vec<usize>> = BTreeMap::new();
    for (index, edge) in edges.iter().enumerate() {
        graph.entry(edge.left.as_str()).or_default().push(index);
        graph.entry(edge.right.as_str()).or_default().push(index);
    }
    graph
}

fn other<'a>(edge: &'a AliasEdge, node: &str) -> &'a str {
    if edge.left == node {
        edge.right.as_str()
    } else {
        edge.left.as_str()
    }
}

/// One id per connected component.  Members of a component share an id, which
/// is all the contradiction check needs and avoids the per-member set clones
/// of a full component map.
fn component_ids<'a>(
    graph: &BTreeMap<&'a str, Vec<usize>>,
    edges: &'a [AliasEdge],
) -> BTreeMap<&'a str, u32> {
    let mut ids: BTreeMap<&'a str, u32> = BTreeMap::new();
    let mut next = 0_u32;
    for node in graph.keys() {
        if ids.contains_key(node) {
            continue;
        }
        ids.insert(node, next);
        let mut queue = VecDeque::from([*node]);
        while let Some(current) = queue.pop_front() {
            let Some(neighbors) = graph.get(current) else {
                continue;
            };
            for index in neighbors {
                let next_node = other(&edges[*index], current);
                if !ids.contains_key(next_node) {
                    ids.insert(next_node, next);
                    queue.push_back(next_node);
                }
            }
        }
        next += 1;
    }
    ids
}

/// Edge indices from `start` to `goal`, breadth first in adjacency order.
fn shortest_path(
    graph: &BTreeMap<&str, Vec<usize>>,
    edges: &[AliasEdge],
    start: &str,
    goal: &str,
) -> Option<Vec<usize>> {
    if start == goal {
        return Some(Vec::new());
    }
    let mut queue = VecDeque::from([start]);
    let mut seen = BTreeSet::from([start]);
    let mut previous: BTreeMap<&str, (&str, usize)> = BTreeMap::new();
    while let Some(node) = queue.pop_front() {
        let Some(neighbors) = graph.get(node) else {
            continue;
        };
        for index in neighbors {
            let next = other(&edges[*index], node);
            if !seen.insert(next) {
                continue;
            }
            previous.insert(next, (node, *index));
            if next == goal {
                let mut path = Vec::new();
                let mut current = goal;
                while current != start {
                    let (parent, edge) = previous.get(current).expect("visited");
                    path.push(*edge);
                    current = parent;
                }
                path.reverse();
                return Some(path);
            }
            queue.push_back(next);
        }
    }
    None
}

/// Revoke the weakest alias on every path between listed opponents.  Returns
/// the revoked `left|right` claim keys in revocation order.
pub fn revoke_contradictions(
    ledger: &mut MappingLedger,
    opponent_pairs: &BTreeSet<BTreeSet<String>>,
) -> Result<Vec<String>, String> {
    revoke_contradictions_at(ledger, opponent_pairs, crate::evidence::now_epoch())
}

pub fn revoke_contradictions_at(
    ledger: &mut MappingLedger,
    opponent_pairs: &BTreeSet<BTreeSet<String>>,
    now: f64,
) -> Result<Vec<String>, String> {
    let mut revoked = Vec::new();
    loop {
        let edges = accepted_alias_edges_at(ledger, now);
        let graph = adjacency(&edges);
        let component_of = component_ids(&graph, &edges);
        let contradiction = opponent_pairs.iter().find_map(|pair| {
            if pair.len() != 2 {
                return None;
            }
            let mut names = pair.iter();
            let left = names.next()?;
            let right = names.next()?;
            let left_component = component_of.get(left.as_str())?;
            let right_component = component_of.get(right.as_str())?;
            (left_component == right_component).then(|| (left.clone(), right.clone()))
        });
        let Some((left, right)) = contradiction else {
            return Ok(revoked);
        };
        let Some(path) = shortest_path(&graph, &edges, &left, &right) else {
            return Ok(revoked);
        };
        if path.is_empty() {
            return Ok(revoked);
        }
        let weakest = path
            .iter()
            .min_by(|left, right| {
                let left = &edges[**left];
                let right = &edges[**right];
                left.confidence
                    .total_cmp(&right.confidence)
                    .then_with(|| left.key().cmp(&right.key()))
            })
            .map(|index| &edges[*index])
            .expect("non-empty path");
        ledger.revoke_at(
            "team_alias",
            &weakest.key(),
            "opponent_contradiction",
            None,
            now,
        )?;
        revoked.push(weakest.key());
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::evidence::{team_alias_key, Evidence};

    fn accept(ledger: &mut MappingLedger, left: &str, right: &str, kind: &str, now: f64) {
        let mut item = Evidence::new(kind);
        item.scan = "s1".into();
        ledger
            .accept_at(
                "team_alias",
                &team_alias_key(left, right),
                &[item],
                kind,
                now,
            )
            .unwrap();
    }

    #[test]
    fn opponent_chains_revoke_the_weakest_edge() {
        let now = 1_800_000_000.0;
        let mut ledger = MappingLedger::new("unused");
        accept(&mut ledger, "Alpha", "Beta", "exact_shared_fixture", now);
        accept(&mut ledger, "Beta", "Gamma", "betradar_shared_id", now);
        let opponents = BTreeSet::from([BTreeSet::from(["alpha".into(), "gamma".into()])]);
        assert_eq!(
            revoke_contradictions_at(&mut ledger, &opponents, now).unwrap(),
            ["alpha|beta"]
        );
        assert_eq!(
            ledger.get("team_alias", "alpha|beta").unwrap().status,
            crate::evidence::REJECTED
        );
        assert!(ledger.is_accepted_at("team_alias", "beta|gamma", now));
    }

    #[test]
    fn a_direct_opponent_pair_is_revoked() {
        let now = 1_800_000_000.0;
        let mut ledger = MappingLedger::new("unused");
        accept(&mut ledger, "Alpha", "Beta", "betradar_shared_id", now);
        let opponents = BTreeSet::from([BTreeSet::from(["alpha".into(), "beta".into()])]);
        assert_eq!(
            revoke_contradictions_at(&mut ledger, &opponents, now).unwrap(),
            ["alpha|beta"]
        );
        assert!(ledger
            .get("team_alias", "alpha|beta")
            .unwrap()
            .contradictions
            .contains(&"opponent_contradiction".into()));
    }

    #[test]
    fn stale_edges_do_not_connect_components() {
        let now = 1_800_000_000.0;
        let mut ledger = MappingLedger::new("unused");
        accept(&mut ledger, "Alpha", "Beta", "betradar_shared_id", now);
        ledger
            .get_mut("team_alias", "alpha|beta")
            .unwrap()
            .last_seen = "2020-01-01T00:00:00".into();
        assert!(accepted_alias_edges_at(&ledger, now).is_empty());
    }

    #[test]
    fn component_ids_are_shared_across_members() {
        let now = 1_800_000_000.0;
        let mut ledger = MappingLedger::new("unused");
        accept(&mut ledger, "Alpha", "Beta", "betradar_shared_id", now);
        accept(&mut ledger, "Beta", "Gamma", "betradar_shared_id", now);
        accept(&mut ledger, "Delta", "Epsilon", "betradar_shared_id", now);
        let edges = accepted_alias_edges_at(&ledger, now);
        let graph = adjacency(&edges);
        let ids = component_ids(&graph, &edges);
        assert_eq!(ids["alpha"], ids["gamma"]);
        assert_ne!(ids["alpha"], ids["delta"]);
        assert_eq!(ids["beta"], ids["gamma"]);
        assert_eq!(ids.len(), graph.len());
    }
}
