"""Інфраструктурна діаграма Sip-Story на AWS.

Запуск: pip install diagrams (потрібен Graphviz), потім python diagram.py.
Результат: sip-story_aws.png поруч із файлом.
"""
from diagrams import Diagram, Cluster
from diagrams.aws.network import Route53, CloudFront, ELB, NATGateway
from diagrams.aws.security import WAF, SecretsManager
from diagrams.aws.storage import S3
from diagrams.aws.compute import EKS, ECR
from diagrams.aws.database import RDS, ElastiCache
from diagrams.aws.integration import MQ
from diagrams.aws.management import Cloudwatch
from diagrams.onprem.client import Users

with Diagram("Sip-Story AWS", show=False, direction="LR"):
    users = Users("Користувачі")
    dns = Route53("Route 53")
    cdn = CloudFront("CloudFront")
    waf = WAF("WAF")
    web = S3("SPA")
    with Cluster("VPC eu-central-1"):
        with Cluster("Public subnets"):
            alb = ELB("ALB")
            nat = NATGateway("NAT")
        with Cluster("Private app subnets"):
            eks = EKS("EKS: gateway,\n7 services, workers")
        with Cluster("Private data subnets"):
            rds = RDS("PostgreSQL\nMulti-AZ")
            redis = ElastiCache("Redis")
            mq = MQ("RabbitMQ")
    files = S3("EPUB files")
    ecr = ECR("ECR")
    secrets = SecretsManager("Secrets")
    mon = Cloudwatch("Monitoring")

    users >> dns >> cdn >> waf
    cdn >> web
    waf >> alb >> eks
    eks >> [rds, redis, mq, files]
    eks >> nat
    ecr >> eks
    secrets >> eks
    eks >> mon
