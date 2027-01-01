MATCH (d:V)<-[:CONTAINS_DECISION]-(g:V)-[:OWNS]->(src:V)-[:SUPPORTS]->(dest:V)
      -[:ON_TAG]->(el:V)<-[:PAIRS_SITE]-(comparison:V)<-[:LISTS]-(entry:V)
WHERE d.rev=$rev AND d.nid=$outerId
RETURN DISTINCT d.nid, g.nid, src.nid, dest.nid, el.nid, comparison.nid, entry.nid
