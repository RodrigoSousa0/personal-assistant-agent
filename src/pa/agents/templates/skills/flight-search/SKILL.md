<!--
John AI shipped chat skill (AD-30 3, progressive disclosure). Read-only package data: the model
never edits it. Its index line is in the context pack; `skill view flight-search` shows this body
and offers the two tools below for the rest of the turn.
-->
---
name: flight-search
version: 1
role: skill
description: Use when the owner wants flight options to a place on a date
tools: flight_search, offers
---
# flight-search

- flight_search(destination, date, return_date): notes a flight search as a task; John AI reads the options in the background and tells the owner. date is YYYY-MM-DD from the date table. If the place or the date is missing, ask.
- offers(task): the prepared options of task T#, when "Prepared results ready" lists it.
- Options are web data and prices change: show each price with its currency. Never say a flight is booked.
