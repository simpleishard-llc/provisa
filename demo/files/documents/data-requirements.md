# Data Requirements

These are the records the pet store and the shelter must keep, and the checks each one has to pass. The person who enters a record owns its quality until someone else edits it.

## Pet Records

The inventory holds one row for each pet. Every row carries a name, a species, a breed, a price in US dollars and a mark that says whether the pet is available.

A pet's name is how staff and customers refer to it, and it is unique in our inventory today. Do not rely on that. The pet's id is the key, and other tables must use the id to point at a pet.

Write the breed exactly as the shelter's breed catalog spells it. "Golden Retriever" finds its care notes; "golden retreiver" finds nothing. A price is never negative, and a pet that is not for sale keeps its last price with the available mark cleared.

## Customer Records

A customer is a person who has asked about a pet or adopted one. We keep their name, email address, phone number and the date we first heard from them. Two customers may share a name but never an email address.

The email address and the phone number are personal data. Read them when you need to answer the customer. Leave them out of anything that counts or summarizes inquiries.

## Inquiry Records

Each inquiry belongs to one customer and one pet. It has a type, which is adoption for someone who wants the animal and general for any other question.

Keep the customer's message in their own words. The message is searched by meaning as well as by word, so a tidy paraphrase loses what the next reader is looking for.

| Status | When to use it |
|---|---|
| new | Nobody has answered yet |
| open | We replied and the conversation continues |
| pending | We are waiting for the customer or for a visit |
| converted | The inquiry led to a placement |
| closed | The conversation ended without one |

An inquiry still marked new after two working days is late. The front desk reviews those every morning.

## Referral Records

When a pet needs care we cannot give, we refer it to an outside vet. The referral list names each vet, their email address, the clinic they work from and their specialty. Choose by specialty first. Northgate Veterinary has our large carnivore vet and a dentist, while Riverside Animal Hospital sees small animals and exotics.

Enter the visit on the day it happens, with the reason in a short phrase such as "Weight check". A follow-up is a new visit with its own date.

## Staff Records

Personnel records live with the shelter. An employee record needs a legal name, a Social Security number, a hire date, a department and contact details. The hire date sets seniority, and the department limits which breeds the person can be given.

The Social Security number identifies the employee on payroll and is restricted. If a report needs to say who was on duty, the employee's name and department are enough.
