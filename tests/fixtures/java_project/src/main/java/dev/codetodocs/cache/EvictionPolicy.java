package dev.codetodocs.cache;

/** Which entry a full {@link BoundedCache} drops. */
public enum EvictionPolicy {
    /** Least recently used: reads move an entry to the back of the line. */
    LRU("least recently used"),
    /** First in, first out: reads do not change the order. */
    FIFO("first in, first out");

    private final String description;

    EvictionPolicy(String description) {
        this.description = description;
    }

    /**
     * A human-readable name.
     *
     * @return the policy spelled out, e.g. {@code "least recently used"}
     */
    public String description() {
        return description;
    }

    /** Why an entry left the cache. */
    public enum Cause {
        /** The cache was full. */
        SIZE,
        /** Its time-to-live ran out. */
        EXPIRED
    }
}
