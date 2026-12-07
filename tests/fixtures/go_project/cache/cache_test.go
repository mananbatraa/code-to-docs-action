package cache

import "testing"

func TestGet(t *testing.T) {
	c := New[string, int](2)
	c.Set("a", 1)
	if v, ok := c.Get("a"); !ok || v != 1 {
		t.Fatalf("got %v %v", v, ok)
	}
}
