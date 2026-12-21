# How the 50 claims were labelled

I labelled the 50 claims in [hand_labels.json](hand_labels.json). The sheet does not show the checker's verdict or the variant name. The labels were fixed before the results were opened, and a second check afterwards changed none of them. I also built the checker, so this is not an independent second opinion.

**Yes** means every fact in the claim is shown by the evidence lines, or follows directly from them using what the HDFS message means. For example, "added to invalidSet" means the replica was marked invalid. Loose words such as "indicates a failure" are fine if the lines show something going wrong.

**No** means any part is not shown: a wrong or missing ID, count, time or order, an event that is not in the lines, or a cause the lines do not show. A guess still counts as "no" when it is softened with "likely" or "suggests".

The evidence is the cited lines for claims with citations, and the whole session for claims from the plain LLM.

One rule was added partway, after reading the cited claims but before seeing any verdict: statements about the session as a whole, such as "the log has no WARN lines", are looked up in the whole session, because the cited lines alone cannot show them.
