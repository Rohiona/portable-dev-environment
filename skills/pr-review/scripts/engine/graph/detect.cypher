MATCH p=(arm:V)-[:DEPENDS_ON*1..42]->(inv:V),
      (inv)-[:SELECTED_BY]->(producer:V)
WHERE inv.complete
WITH arm, inv, producer, any(step IN nodes(p) WHERE step.changed) AS along
MATCH (consumer:V)-[:HAS_ARM]->(arm)-[:`ON`]->(lit:V)<-[:`ON`]-(:V)<-[:HAS_ARM]-(producer),
      (consumer)-[:READS]->(source:V)<-[:READS]-(inv)
WHERE consumer.pk <> producer.pk AND (consumer.changed OR producer.changed OR along)
WITH DISTINCT consumer, producer, lit, inv
MATCH (consumer)-[:HAS_ARM]->(:V)-[:`ON`]->(v:V)<-[:`ON`]-(:V)<-[:HAS_ARM]-(producer)
WITH consumer, producer, lit, inv, count(DISTINCT v.pk) AS shared
WHERE shared >= 2
MATCH (inv)-[:RETURNS]->(valueNode:V)
WITH consumer, producer, lit, inv, count(DISTINCT valueNode.pk) AS valuesCount
WHERE valuesCount >= 2
RETURN DISTINCT consumer.rev, consumer.nid, producer.nid, lit.nid, inv.nid
