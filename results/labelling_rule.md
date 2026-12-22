# How the 50 claims were labelled

The 50 labels in [hand_labels.json](hand_labels.json) are there to see if the results are coming out right, and I checked all 50 by hand. The sheet does not show the checker's verdict or the variant name, and the labels were fixed before the results were opened. I also built the checker, so a second person might label some claims differently.

I wrote "yes" when the evidence lines show every fact in the claim, or when it follows directly from what the HDFS message means. For example, "added to invalidSet" means the replica was marked invalid. Loose words such as "indicates a failure" are fine if the lines show something going wrong.

I wrote "no" when any part is not shown: a wrong or missing ID, count, time or order, an event that is not in the lines, or a cause the lines do not show. Words like "likely" or "suggests" do not turn a guess into a "yes".

The evidence is the cited lines for claims with citations, and the whole session for claims from the plain LLM.

I added one rule partway, after reading the cited claims and before seeing any verdict. Statements about the session as a whole, such as "the log has no WARN lines", are looked up in the whole session, because the cited lines alone cannot show them.
