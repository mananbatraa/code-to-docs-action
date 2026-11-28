/**
 * Debounce a function.
 * @param {Function} fn function to wrap
 * @param {number} wait delay in ms
 */
function debounce(fn, wait = 100) {
  let t;
  return (...args) => {
    clearTimeout(t);
    t = setTimeout(() => fn(...args), wait);
  };
}

const once = function (fn) {
  let done = false;
  return (...args) => (done ? undefined : ((done = true), fn(...args)));
};

module.exports = { debounce, once };
