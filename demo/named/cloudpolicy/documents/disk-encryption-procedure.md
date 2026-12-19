# Disk Encryption Operating Procedure

This procedure tells application teams and the security team how the disk-encryption control of the cloud security policy is carried out day to day. It applies to every virtual machine and every disk in the company's Azure subscriptions, AWS accounts and Google Cloud projects.

## Virtual Machines

A virtual machine is any compute instance an application team runs in one of the three clouds. Each one is named for its team and purpose, and a database server has -db- in its name. The machine's name is how incidents, reviews and exceptions refer to it, so a machine is never renamed while an incident about it is open.

## Customer-Managed Keys

Every disk attached to a virtual machine is encrypted with a customer-managed key: a key the company creates and rotates in its own key vault, never one the cloud provider manages for it. A disk is identified by its name in every ticket. A disk the cloud encrypts with its own key is a violation, even though it is encrypted.

## Measuring Coverage

CMEK coverage is the share of disks that carry a customer-managed key, counted over every disk in the inventory. The security lead reports it each week by cloud and by application team. A team below 95 percent explains the gap at the next review.

## Exceptions

A team that cannot move a disk to a customer-managed key files a policy exception before the disk goes live. An exception lasts 90 days and is filed against the disk by name. When it lapses the disk is a violation again.

## Incident Handling

The security team opens one incident for each disk found without a customer-managed key. The short description says what was found in plain words, and the incident cites the policy section it enforces. Critical incidents are fixed within 7 days, high within 14, moderate within 30 and low within 90. An incident is open until the disk is fixed and the team confirms it.
