//go:build !tinygo

// Package cache is a small generic LRU cache with per-entry expiry.
//
// A Cache is safe for concurrent use by multiple goroutines.
package cache

import (
	"errors"
	"sync"
	"time"
)

// DefaultCapacity is used when New is given a capacity below one.
const DefaultCapacity = 128

// Eviction reasons reported to an OnEvict callback.
const (
	// Expired means the entry outlived its TTL.
	Expired Reason = iota
	Capacity // evicted to make room
	removed
)

// ErrNotFound is returned by MustGet for a missing key.
var ErrNotFound = errors.New("cache: key not found")

// Reason says why an entry left the cache.
type Reason int

// Cache is a fixed-capacity LRU cache.
type Cache[K comparable, V any] struct {
	// OnEvict, if set, is called for every evicted entry.
	OnEvict func(key K, value V, why Reason)
	TTL     time.Duration `json:"ttl"` // zero means entries never expire

	mu    sync.Mutex
	items map[K]*entry[K, V]
	*stats
}

type entry[K comparable, V any] struct {
	key   K
	value V
}

// Store is what a Cache offers to callers that only read and write.
type Store[K comparable, V any] interface {
	// Get returns the value for key and whether it was present.
	Get(key K) (V, bool)
	Set(key K, value V) // adds or replaces a value
}

// New returns an empty cache holding at most capacity entries.
func New[K comparable, V any](capacity int, opts ...Option) *Cache[K, V] {
	if capacity < 1 {
		capacity = DefaultCapacity
	}
	return &Cache[K, V]{items: make(map[K]*entry[K, V], capacity)}
}

// Option configures a Cache.
type Option func(*options)

type options struct{}

type stats struct{ hits, misses int }
