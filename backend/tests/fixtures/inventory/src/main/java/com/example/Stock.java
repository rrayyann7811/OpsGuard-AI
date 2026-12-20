package com.example;

import java.util.Map;

public final class Stock {
    private final Map<String, Integer> available;

    public Stock(Map<String, Integer> available) {
        this.available = available;
    }

    public int remaining(String sku) {
        return available.getOrDefault(sku, 0);
    }

    public void reserve(String sku, int count) {
        if (count < 1) {
            throw new IllegalArgumentException("invalid quantity");
        }

        int current = remaining(sku);
        if (current < count) {
            throw new IllegalStateException("insufficient inventory");
        }
        available.put(sku, current - count);
    }
}
