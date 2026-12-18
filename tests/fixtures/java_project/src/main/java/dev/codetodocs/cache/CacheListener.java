package dev.codetodocs.cache;

/**
 * Hears about entries leaving a {@link BoundedCache}.
 *
 * @param <K> the key type
 * @param <V> the value type
 */
@FunctionalInterface
public interface CacheListener<K, V> {
    /// Called when an entry is evicted.
    ///
    /// Runs under the cache's lock, so it must not call back into the cache.
    ///
    /// @param key the evicted key
    /// @param value the evicted value
    /// @param cause why the entry left
    void onEvict(K key, V value, EvictionPolicy.Cause cause);

    /**
     * A listener that ignores every eviction.
     *
     * @param <K> the key type
     * @param <V> the value type
     * @return a listener that does nothing
     */
    static <K, V> CacheListener<K, V> noop() {
        return (key, value, cause) -> { };
    }
}
