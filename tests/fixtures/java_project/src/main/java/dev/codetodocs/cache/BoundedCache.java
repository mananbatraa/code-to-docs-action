// Copyright (c) code-to-docs contributors. MIT License.
package dev.codetodocs.cache;

import java.time.Clock;
import java.time.Duration;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.Optional;

/**
 * A thread-safe cache that holds at most {@code capacity} entries.
 *
 * <p>When it is full, the {@link EvictionPolicy} picks the entry to drop and every
 * registered {@link CacheListener} hears about it. Entries may also expire after a
 * time-to-live.
 *
 * <pre>{@code
 * BoundedCache<String, Integer> cache = new BoundedCache<>(2, EvictionPolicy.LRU);
 * cache.put("a", 1);
 * cache.get("a"); // Optional[1]
 * }</pre>
 *
 * @param <K> the key type
 * @param <V> the value type
 */
public final class BoundedCache<K, V> {
    /** The capacity used by {@link #BoundedCache()}. */
    public static final int DEFAULT_CAPACITY = 128;

    /** Read-only view of how often lookups hit. */
    protected final CacheStats.Builder stats = new CacheStats.Builder();

    private final int capacity;
    private final EvictionPolicy policy;
    private final Clock clock;
    private final Map<K, Entry<V>> entries;
    private final List<CacheListener<? super K, ? super V>> listeners = new ArrayList<>();

    /** Creates a cache with {@link #DEFAULT_CAPACITY} entries and LRU eviction. */
    public BoundedCache() {
        this(DEFAULT_CAPACITY, EvictionPolicy.LRU);
    }

    /**
     * Creates a cache.
     *
     * @param capacity the most entries the cache holds
     * @param policy which entry to evict when it is full
     * @throws IllegalArgumentException if {@code capacity} is not positive
     */
    public BoundedCache(int capacity, EvictionPolicy policy) {
        this(capacity, policy, Clock.systemUTC());
    }

    BoundedCache(int capacity, EvictionPolicy policy, Clock clock) {
        if (capacity <= 0) {
            throw new IllegalArgumentException("capacity must be positive: " + capacity);
        }
        this.capacity = capacity;
        this.policy = Objects.requireNonNull(policy, "policy");
        this.clock = Objects.requireNonNull(clock, "clock");
        this.entries = new LinkedHashMap<>(16, 0.75f, policy == EvictionPolicy.LRU);
    }

    /**
     * Looks up a key.
     *
     * @param key the key to look up
     * @return the value, or empty when the key is absent or expired
     */
    public synchronized Optional<V> get(K key) {
        Entry<V> entry = entries.get(key);
        if (entry == null || entry.expired(clock.millis())) {
            if (entry != null) {
                remove(key, EvictionPolicy.Cause.EXPIRED);
            }
            stats.miss();
            return Optional.empty();
        }
        stats.hit();
        return Optional.of(entry.value);
    }

    /**
     * Looks up a key, computing and storing its value when it is missing.
     *
     * @param key the key to look up
     * @param loader computes the value of a missing key
     * @return the cached or computed value
     * @throws NullPointerException if {@code loader} returns {@code null}
     */
    public synchronized V get(K key, java.util.function.Function<? super K, ? extends V> loader) {
        Optional<V> cached = get(key);
        if (cached.isPresent()) {
            return cached.get();
        }
        V value = Objects.requireNonNull(loader.apply(key), "loader returned null");
        put(key, value);
        return value;
    }

    /**
     * Stores a value that never expires.
     *
     * @param key the key
     * @param value the value
     */
    public void put(K key, V value) {
        put(key, value, null);
    }

    /**
     * Stores a value that expires after {@code ttl}.
     *
     * @param key the key
     * @param value the value
     * @param ttl how long the entry lives; {@code null} for forever
     */
    public synchronized void put(K key, V value, Duration ttl) {
        long expiresAt = ttl == null ? Long.MAX_VALUE : clock.millis() + ttl.toMillis();
        entries.put(key, new Entry<>(value, expiresAt));
        while (entries.size() > capacity) {
            K victim = entries.keySet().iterator().next();
            remove(victim, EvictionPolicy.Cause.SIZE);
        }
    }

    /**
     * Registers a listener for evictions.
     *
     * @param listener called once per evicted entry, under the cache's lock
     */
    public synchronized void addListener(CacheListener<? super K, ? super V> listener) {
        listeners.add(Objects.requireNonNull(listener, "listener"));
    }

    /**
     * Returns the number of live entries.
     *
     * @return the entry count, expired entries included until they are read
     */
    public synchronized int size() {
        return entries.size();
    }

    /**
     * Snapshot of the hit and miss counters.
     *
     * @return the counters at the time of the call
     */
    public synchronized CacheStats stats() {
        return stats.build(entries.size());
    }

    private void remove(K key, EvictionPolicy.Cause cause) {
        Entry<V> entry = entries.remove(key);
        if (entry != null) {
            listeners.forEach(l -> l.onEvict(key, entry.value, cause));
        }
    }

    /** One stored value and when it expires. */
    private record Entry<V>(V value, long expiresAt) {
        boolean expired(long now) {
            return now >= expiresAt;
        }
    }
}
