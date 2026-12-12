//! Least-recently-used eviction for [`crate::Cache`].

use std::hash::Hash;

use crate::Cache;

impl<K: Eq + Hash + Clone, V> Cache<K, V> {
    /// Removes the least recently used entry and returns its key, or `None` when
    /// the cache is empty.
    pub fn evict_lru(&mut self) -> Option<K> {
        let key = self.entries.iter().min_by_key(|(_, e)| e.used).map(|(k, _)| k.clone())?;
        self.entries.remove(&key);
        Some(key)
    }

    /// Drops every expired entry and returns how many were removed.
    pub fn purge_expired(&mut self) -> usize {
        let before = self.entries.len();
        let now = std::time::Instant::now();
        self.entries.retain(|_, e| e.expires_at > now);
        before - self.entries.len()
    }
}
