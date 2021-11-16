#!/usr/bin/env python

def get(filename):
    d = {}
    with open(filename) as f:
        for line in f:
            (key, val) = line.split("\t")
            d[str(key).strip()] = str(val).strip()
    return d
