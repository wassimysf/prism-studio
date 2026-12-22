# Accuracy evaluation

`python -m evaluation.run` builds seeded cases with a known answer, audits each one through the real engine and counts
what it gets right. The cases are generated in memory when the script runs. Nothing here is part of the installed
application, and no generated data is stored in the repository.

Each check gets faulty cases, matching sound ones, and *near misses*: sound records that look suspicious, such as a
correctly rounded metric or a training set that ends hours before the test set starts on the same day.

Read the numbers for what they are. The cases follow rules we wrote, so a perfect score shows that the engine applies
those rules correctly across formats and sizes. It does not predict accuracy on studies nobody has seen.
