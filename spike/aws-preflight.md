# E7 (optional EKS) — read-only pre-flight

Status: **CONDITIONAL GO** (see Results below and `DECISIONS.md` D7). Nothing in AWS has been created. Only the read-only commands below were run, by the account owner. Account ID and IAM user name are deliberately not recorded.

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

Superseded by DECISIONS.md D7 (2026-12-12); kept for the record.

GO only if **all**: plan state shows credits ≥ 2× the cost estimate (computed from the API prices above, 2 h, 1 cluster + 2 nodes, EBS, public IPv4; ≤ RM10), the plan allows EKS (CreateCluster not Paid-plan-only per Console/plan state), a budget alarm exists or is created at RM10, and the auto-destroy timer is in place. Otherwise NO-GO and E7 is dropped (documented, not hidden).

## Results (2026-12-12)

Read-only output from the commands above, run by the account owner.

| Item | Result | Source |
|---|---|---|
| Account plan | **FREE**, status **ACTIVE** | `aws freetier get-account-plan-state` |
| Remaining credits | **$159.97** | same |
| Plan expiry | **2027-04-23** | same |
| Budget | exists: **$5/month**, gross cost (credits excluded) | `aws budgets describe-budgets` |
| EKS on the Free plan | EKS is listed under "AWS services included in the Free Tier" | https://docs.aws.amazon.com/accounts/latest/reference/supported-services-sign-up-new.html |
| t3.small | 0.0264 USD/h | Price List API, ap-southeast-1, Linux, shared |
| t3.medium | 0.0528 USD/h | same |
| t4g.small | 0.0212 USD/h | same |
| t4g.medium | 0.0424 USD/h | same |
| EKS control plane | $0.10/h | https://aws.amazon.com/eks/pricing/ ("$0.10 per cluster per hour"). The Price List query for AmazonEKS returned only Auto Mode rows, so this comes from the docs |
| EBS gp3 | **not retrieved** (the query returned an empty result) | — |
| T3 surplus credits | $0.05 per vCPU-hour (Linux), "the same … across all regions" | https://aws.amazon.com/ec2/pricing/on-demand/ (T3 Unlimited Mode Pricing) |
| T3 default credit mode | "T3 instances start in Unlimited mode by default" | https://aws.amazon.com/ec2/instance-types/t3/ |
| t3.medium baseline | 20% per vCPU | https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/burstable-credits-baseline-concepts.html |

### Cost estimate: one E7 session

Assumptions: 2 h wall-clock (the auto-destroy cap), 1 cluster, 2× t3.medium nodes in public subnets, no NAT gateway, no LoadBalancer, control-plane logging off, k6 in-cluster (no meaningful egress). USD→MYR 4.1725 (BNM middle rate, 11 Dec 2026).

| Line | Arithmetic | USD | RM |
|---|---|---|---|
| EKS control plane | 1 × $0.10/h × 2 h | 0.2000 | 0.83 |
| EC2 2× t3.medium | 2 × $0.0528/h × 2 h | 0.2112 | 0.88 |
| T3 burst surplus (worst case) | 2 nodes × 2 vCPU × (100% − 20% baseline) × 2 h = 6.4 vCPU-h × $0.05 | 0.3200 | 1.34 |
| Public IPv4 (2 nodes) | 2 × $0.005/h × 2 h | 0.0200 | 0.08 |
| EBS gp3 node volumes | 2 × 20 GiB (assumed size, confirmed in Terraform) × 2 h / 730 h = 0.1096 GB-month × gp3 price | **not priced** | **not priced** |
| **Total excl. EBS** | | **0.7512** | **3.13** |

The burst line is an upper bound: it assumes both nodes run at 100% CPU for the full 2 h and earn no credits. If t4g.medium is chosen instead, EC2 is 2 × $0.0424 × 2 = $0.1696, and the T3 burst line doesn't apply as computed (T4g credit terms not checked). EBS is the only unpriced line. It must be priced (re-run the gp3 query without the `productFamily` filter) before final GO. Against the caps: the RM10 hard cap leaves RM6.87 for EBS plus margin. Credits ($159.97) are far above 2× the estimate ($1.50 excl. EBS).

### Still required for final GO (checked at E7 pre-flight, not now)

See `DECISIONS.md` D7.
