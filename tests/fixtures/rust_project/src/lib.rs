//! A small bounded key-value cache.
//!
//! Entries expire after a time-to-live, and the least recently used entry is
//! evicted when the cache is full.

use std::collections::HashMap;
use std::hash::Hash;
use std::time::{Duration, Instant};

pub mod lru;
mod stats;

pub use stats::CacheStats;

/// Everything most programs need: `use kvcache::prelude::*;`.
pub mod prelude {
    pub use crate::{Cache, CacheError, Store};
}

/// Default number of entries a [`Cache`] holds.
pub const DEFAULT_CAPACITY: usize = 128;

/// The result type of cache operations.
pub type Result<T> = std::result::Result<T, CacheError>;

/// Why a cache operation failed.
#[derive(Debug, Clone, PartialEq, Eq)]
#[non_exhaustive]
pub enum CacheError {
    /// The cache holds `capacity` entries and none could be evicted.
    Full { capacity: usize },
    /// The entry's time-to-live is zero.
    ZeroTtl,
}

/// Something that stores values by key.
pub trait Store<K, V> {
    /// How the store reports a lookup miss.
    type Miss;

    /// Returns the value stored under `key`.
    ///
    /// # Errors
    ///
    /// Returns `Self::Miss` when `key` is absent or expired.
    fn get(&mut self, key: &K) -> std::result::Result<&V, Self::Miss>;

    /// Number of live entries.
    fn len(&self) -> usize;

    /// `true` when the store holds no entries.
    fn is_empty(&self) -> bool {
        self.len() == 0
    }
}

/// A bounded cache with per-entry expiry.
///
/// # Examples
///
/// ```
/// # use std::time::Duration;
/// use kvcache::Cache;
///
/// let mut cache = Cache::new(2);
/// cache.put("a", 1, Duration::from_secs(60)).unwrap();
/// assert_eq!(cache.peek(&"a"), Some(&1));
/// ```
#[derive(Debug)]
pub struct Cache<K, V>
where
    K: Eq + Hash,
{
    /// Maximum number of entries.
    pub capacity: usize,
    entries: HashMap<K, Entry<V>>,
    tick: u64, // logical clock for recency
}

#[derive(Debug)]
struct Entry<V> {
    value: V,
    expires_at: Instant,
    used: u64,
}

impl<K: Eq + Hash + Clone, V> Cache<K, V> {
    /// Creates an empty cache holding at most `capacity` entries.
    ///
    /// # Panics
    ///
    /// If `capacity` is zero.
    #[must_use]
    pub fn new(capacity: usize) -> Self {
        assert!(capacity > 0, "capacity must be positive");
        Self { capacity, entries: HashMap::new(), tick: 0 }
    }

    /// Stores `value` under `key` for `ttl`, evicting the least recently used
    /// entry when the cache is full.
    ///
    /// # Arguments
    ///
    /// * `key` - the key to store under; an existing entry is replaced.
    /// * `value` - the value to store.
    /// * `ttl` - how long the entry stays live.
    ///
    /// # Errors
    ///
    /// * [`CacheError::ZeroTtl`] if `ttl` is zero.
    /// * [`CacheError::Full`] if nothing could be evicted.
    pub fn put(&mut self, key: K, value: V, ttl: Duration) -> Result<Option<V>> {
        if ttl.is_zero() {
            return Err(CacheError::ZeroTtl);
        }
        if !self.entries.contains_key(&key) && self.entries.len() >= self.capacity {
            self.evict_lru().ok_or(CacheError::Full { capacity: self.capacity })?;
        }
        self.tick += 1;
        let entry = Entry { value, expires_at: Instant::now() + ttl, used: self.tick };
        Ok(self.entries.insert(key, entry).map(|old| old.value))
    }

    /// Returns the live value under `key` without touching its recency.
    pub fn peek(&self, key: &K) -> Option<&V> {
        self.entries
            .get(key)
            .filter(|e| e.expires_at > Instant::now())
            .map(|e| &e.value)
    }

    /// Async variant of [`Cache::put`] for callers inside a runtime.
    pub async fn put_async(&mut self, key: K, value: V, ttl: Duration) -> Result<Option<V>> {
        self.put(key, value, ttl)
    }

    pub(crate) fn touch(&mut self, key: &K) {
        self.tick += 1;
        if let Some(entry) = self.entries.get_mut(key) {
            entry.used = self.tick;
        }
    }
}

impl<K: Eq + Hash + Clone, V> Store<K, V> for Cache<K, V> {
    type Miss = ();

    fn get(&mut self, key: &K) -> std::result::Result<&V, ()> {
        self.touch(key);
        self.peek(key).ok_or(())
    }

    fn len(&self) -> usize {
        self.entries.len()
    }
}

/// Builds a [`Cache`] from `key => value` pairs with a one-hour time-to-live.
#[macro_export]
macro_rules! cache {
    ($($k:expr => $v:expr),* $(,)?) => {{
        let mut c = $crate::Cache::new($crate::DEFAULT_CAPACITY);
        $( c.put($k, $v, ::std::time::Duration::from_secs(3600)).unwrap(); )*
        c
    }};
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn put_then_peek() {
        let mut c = Cache::new(1);
        c.put(1, "a", Duration::from_secs(1)).unwrap();
        assert_eq!(c.peek(&1), Some(&"a"));
    }
}
