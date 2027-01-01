MATCH p=(arm:V)-[:DEPENDS_ON*1..42]->(inv:V)
WITH arm,inv,list_transform(nodes(p), v -> v.nid) AS route
MATCH (d:V)-[:HAS_ARM]->(arm)-[:`ON`]->(choice:V),
      (inv)-[:SELECTED_BY]->(target:V),
      (d)-[:READS]->(source:V)<-[:READS]-(inv)
RETURN d.rev,d.nid,target.nid,choice.nid,inv.nid,source.nid,route
