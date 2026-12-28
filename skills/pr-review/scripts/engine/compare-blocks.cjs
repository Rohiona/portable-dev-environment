"use strict"

// Feed only the in-memory, isolated field operations to the comparison runner.
const { main } = require("./probe.cjs")
const compare = require("./compare-functions.cjs")
const blockPair = require("./parts/block-pair.cjs")

main(input => compare(blockPair(input)))
