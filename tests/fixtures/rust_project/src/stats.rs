//! Point-in-time numbers about a [`Cache`].

use std::hash::Hash;
use std::time::Instant;

use crate::Cache;

/// How full a cache is.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct CacheStats {
    /// Entries that have not expired.
    pub live: usize,
    /// Expired entries that still take up room.
    pub expired: usize,
}

impl CacheStats {
    /// Number of entries held, expired ones included.
    pub fn total(&self) -> usize {
        self.live + self.expired
    }
}

impl<K: Eq + Hash + Clone, V> Cache<K, V> {
    /// Counts the live and expired entries.
    pub fn stats(&self) -> CacheStats {
        let now = Instant::now();
        let live = self.entries.values().filter(|e| e.expires_at > now).count();
        CacheStats { live, expired: self.entries.len() - live }
    }
}

#[cfg(test)]
mod tests {
    use std::time::Duration;

    use super::*;

    #[test]
    fn counts_live_entries() {
        let mut cache = Cache::new(2);
        cache.put("a", 1, Duration::from_secs(60)).unwrap();
        let stats = cache.stats();
        assert_eq!(stats, CacheStats { live: 1, expired: 0 });
        assert_eq!(stats.total(), 1);
    }
}
