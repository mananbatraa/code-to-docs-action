"""Basic 2D shapes.

Shapes know their own area and can be scaled.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

__all__ = ["Circle", "Rectangle", "total_area"]


@dataclass
class Circle:
    """A circle centred at the origin."""

    radius: float

    def area(self) -> float:
        """Return the area of the circle."""
        return math.pi * self.radius**2

    def scale(self, factor: float = 2.0) -> Circle:
        """Return a scaled copy.

        Args:
            factor: Multiplier applied to the radius.

        Returns:
            A new circle.

        Raises:
            ValueError: If factor is not positive.
        """
        if factor <= 0:
            raise ValueError("factor must be positive")
        return Circle(self.radius * factor)

    def _cache_key(self) -> str:
        return f"circle:{self.radius}"


class Rectangle:
    def __init__(self, width: float, height: float) -> None:
        self.width = width
        self.height = height

    def area(self) -> float:
        return self.width * self.height


def total_area(*shapes: Circle | Rectangle) -> float:
    """Sum the areas of ``shapes``.

    Example:
        >>> total_area(Circle(1), Rectangle(2, 3))
    """
    return sum(shape.area() for shape in shapes)


def helper_not_exported() -> None:
    pass
