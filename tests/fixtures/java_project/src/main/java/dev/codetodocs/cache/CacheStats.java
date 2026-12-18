package dev.codetodocs.cache;

/**
 * Point-in-time counters of a {@link BoundedCache}.
 *
 * @param hits lookups that found a live entry
 * @param misses lookups that found nothing
 * @param size entries held when the snapshot was taken
 */
public record CacheStats(long hits, long misses, int size) {
    /**
     * Validates the counters.
     *
     * @throws IllegalArgumentException if a counter is negative
     */
    public CacheStats {
        if (hits < 0 || misses < 0 || size < 0) {
            throw new IllegalArgumentException("counters must not be negative");
        }
    }

    /**
     * The share of lookups that hit.
     *
     * @return a ratio in {@code [0, 1]}; {@code 0} before the first lookup
     */
    public double hitRate() {
        long total = hits + misses;
        return total == 0 ? 0 : (double) hits / total;
    }

    /** Mutable counters behind {@link BoundedCache#stats()}. */
    public static final class Builder {
        private long hits;
        private long misses;

        /** Creates zeroed counters. */
        public Builder() {
        }

        void hit() {
            hits++;
        }

        void miss() {
            misses++;
        }

        /**
         * Freezes the counters.
         *
         * @param size the cache's current size
         * @return an immutable snapshot
         */
        public CacheStats build(int size) {
            return new CacheStats(hits, misses, size);
        }
    }
}
