# E7 (optional EKS) — read-only pre-flight

Status: **PENDING** — needs account output. Nothing in AWS has been created or called from this repo.

## What official docs say (read 2026-12-12)

| Question | Finding | Source |
|---|---|---|
| Free plan length | "ends after six months or when your credits are fully used - whichever occurs first" | https://docs.aws.amazon.com/awsaccountbilling/latest/aboutv2/free-tier-plans.html |
| Credits | "$100 in credits immediately … earn up to $100 more" | https://aws.amazon.com/free/ |
| Services on Free plan | "Limited to select services only"; excludes "services and features that could possibly deplete your credits" | https://aws.amazon.com/free/ ; free-tier-plans.html |
| Paid-only list | Terms: "Use of certain AWS services or features (listed here, or as otherwise identified in the AWS Console) requires a Paid Plan account" — the linked page has no list | https://aws.amazon.com/free/terms/ |
| **EKS on Free plan / credits pay EKS?** | **Not stated on any page read** | — |
| EKS nodes billing | "you are charged for the instance capacity through Amazon EC2" | https://aws.amazon.com/eks/pricing/ |
| EKS control plane | "$0.10 per cluster per hour" (standard support) | https://aws.amazon.com/eks/pricing/ |
| Public IPv4 | "Hourly charge for In-use Public IPv4 Address $0.005" | https://aws.amazon.com/vpc/pricing/ |
| EBS free tier | "30 GB of storage, 2 million I/Os, and 1 GB of snapshot storage" (plan type not stated) | https://aws.amazon.com/ebs/pricing/ |
| CloudWatch Logs free tier | "5 GB Data (ingestion, archive storage, and data scanned by Logs Insights queries)" | https://aws.amazon.com/cloudwatch/pricing/ |
| EC2 t3/t4g, EBS gp3, CW Logs regional prices | Not in page text (JS-rendered) → get from Price List API below | — |
| USD→MYR | 4.1725, BNM middle rate 12:00, as of 11 Dec 2026 | https://data.bnm.gov.my/dashboards/exchange-rates?view=table_builder |
| Doc inconsistency | Credit expiry: FAQ says 6 months; Terms/EBS page say 12 months | /free/free-tier-faqs/ vs /free/terms/ |

## Commands for Zeeqie to run (all read-only; Pricing API is free)

```sh
aws --version
aws sts get-caller-identity
# Plan type (FREE/PAID), status, remaining credits, expiry
aws freetier get-account-plan-state --region us-east-1
aws budgets describe-budgets --account-id "$(aws sts get-caller-identity --query Account --output text)"

# Official price list, Singapore (ap-southeast-1). Paste the 'pricePerUnit' lines.
P='aws pricing get-products --region us-east-1 --output json'
for T in t3.small t3.medium t4g.small t4g.medium; do
  $P --service-code AmazonEC2 --filters \
    Type=TERM_MATCH,Field=regionCode,Value=ap-southeast-1 Type=TERM_MATCH,Field=instanceType,Value=$T \
    Type=TERM_MATCH,Field=operatingSystem,Value=Linux Type=TERM_MATCH,Field=tenancy,Value=Shared \
    Type=TERM_MATCH,Field=preInstalledSw,Value=NA Type=TERM_MATCH,Field=capacitystatus,Value=Used \
    | grep -o '"USD": *"[0-9.]*"' | head -1 | sed "s/^/$T /"
done
$P --service-code AmazonEKS --filters Type=TERM_MATCH,Field=regionCode,Value=ap-southeast-1 \
  | grep -oE '"(usagetype|USD)": *"[^"]*"' | paste - - | head -10
$P --service-code AmazonEC2 --filters Type=TERM_MATCH,Field=regionCode,Value=ap-southeast-1 \
  Type=TERM_MATCH,Field=volumeApiName,Value=gp3 Type=TERM_MATCH,Field=productFamily,Value=Storage \
  | grep -o '"USD": *"[0-9.]*"' | head -1 | sed 's/^/gp3 GB-month /'
```

If any line prints nothing, paste that too — an empty result is information, not a guess to fill in.

## Go/no-go rule (PROPOSED)

GO only if **all**: plan state shows credits ≥ 2× the cost estimate (computed from the API prices above, 2 h, 1 cluster + 2 nodes, EBS, public IPv4; ≤ RM10), the plan allows EKS (CreateCluster not Paid-plan-only per Console/plan state), a budget alarm exists or is created at RM10, and the auto-destroy timer is in place. Otherwise NO-GO and E7 is dropped (documented, not hidden).
