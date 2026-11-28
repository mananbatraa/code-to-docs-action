/**
 * @file Shopping cart helpers.
 */

export interface LineItem {
  sku: string;
  quantity: number;
  unitPrice: number;
}

/**
 * Compute the total price of the items.
 * @param items - Items in the cart.
 * @param discount - Fraction to take off, between 0 and 1.
 * @returns The total after discount.
 * @throws {RangeError} When discount is outside [0, 1].
 */
export function total(items: LineItem[], discount = 0): number {
  if (discount < 0 || discount > 1) throw new RangeError("bad discount");
  return items.reduce((sum, i) => sum + i.quantity * i.unitPrice, 0) * (1 - discount);
}

/** A cart that holds line items. */
export class Cart {
  private items: LineItem[] = [];

  /** Add an item, merging quantities for the same SKU. */
  add(item: LineItem): void {
    const existing = this.items.find((i) => i.sku === item.sku);
    if (existing) existing.quantity += item.quantity;
    else this.items.push({ ...item });
  }

  private reset(): void {
    this.items = [];
  }

  static empty(): Cart {
    return new Cart();
  }
}

export const formatPrice = (cents: number, currency: string = "USD"): string =>
  `${currency} ${(cents / 100).toFixed(2)}`;

function internalHelper() {}
