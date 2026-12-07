package cache

// Get returns the value for key and whether it was present.
//
// A hit moves the entry to the front of the LRU list.
func (c *Cache[K, V]) Get(key K) (V, bool) {
	c.mu.Lock()
	defer c.mu.Unlock()
	if e, ok := c.items[key]; ok {
		return e.value, true
	}
	var zero V
	return zero, false
}

// Set adds or replaces the value for key.
func (c *Cache[K, V]) Set(key K, value V) {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.items[key] = &entry[K, V]{key: key, value: value}
}

// String names the reason.
func (r Reason) String() string {
	switch r {
	case Expired:
		return "expired"
	case Capacity:
		return "capacity"
	}
	return "removed"
}

func (c *Cache[K, V]) evict(key K) { delete(c.items, key) }
