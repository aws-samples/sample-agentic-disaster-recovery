# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

# Optional control-panel network (test/demo convenience).
#
# Production deployments bring their own governed VPC and pass cp_vpc_id /
# cp_public_subnet_ids / cp_private_subnet_ids. For a self-contained test or demo
# (e.g. a fresh burner account with only a default VPC), set
# cp_create_network = true and this file provisions a minimal 2-AZ VPC:
#   - 2 public subnets  (ALB)      + Internet Gateway
#   - 2 private subnets (ECS tasks) + a single NAT Gateway for egress
#
# The locals below resolve the "effective" network the control-panel resources
# consume, so control_panel.tf references local.cp_* rather than var.cp_* and
# works unchanged whether the network is created here or supplied externally.

locals {
  cp_network_managed = var.cp_enabled && var.cp_create_network

  cp_vpc_id   = local.cp_network_managed ? one(aws_vpc.cp[*].id) : var.cp_vpc_id
  cp_vpc_cidr = local.cp_network_managed ? one(aws_vpc.cp[*].cidr_block) : var.cp_vpc_cidr

  cp_public_subnet_ids  = local.cp_network_managed ? aws_subnet.cp_public[*].id : var.cp_public_subnet_ids
  cp_private_subnet_ids = local.cp_network_managed ? aws_subnet.cp_private[*].id : var.cp_private_subnet_ids
}

data "aws_availability_zones" "cp" {
  count = local.cp_network_managed ? 1 : 0
  state = "available"
}

resource "aws_vpc" "cp" {
  count = local.cp_network_managed ? 1 : 0

  cidr_block           = var.cp_vpc_cidr
  enable_dns_support   = true
  enable_dns_hostnames = true

  tags = { Name = "${var.project_name}-dr-cp-vpc" }
}

resource "aws_internet_gateway" "cp" {
  count = local.cp_network_managed ? 1 : 0

  vpc_id = aws_vpc.cp[0].id
  tags   = { Name = "${var.project_name}-dr-cp-igw" }
}

resource "aws_subnet" "cp_public" {
  count = local.cp_network_managed ? 2 : 0

  vpc_id                  = aws_vpc.cp[0].id
  cidr_block              = cidrsubnet(var.cp_vpc_cidr, 8, count.index)
  availability_zone       = data.aws_availability_zones.cp[0].names[count.index]
  map_public_ip_on_launch = false # ALB + NAT get their own addresses; nothing here needs auto-assign

  tags = { Name = "${var.project_name}-dr-cp-public-${count.index}" }
}

resource "aws_subnet" "cp_private" {
  count = local.cp_network_managed ? 2 : 0

  vpc_id            = aws_vpc.cp[0].id
  cidr_block        = cidrsubnet(var.cp_vpc_cidr, 8, count.index + 10)
  availability_zone = data.aws_availability_zones.cp[0].names[count.index]

  tags = { Name = "${var.project_name}-dr-cp-private-${count.index}" }
}

resource "aws_eip" "cp_nat" {
  count = local.cp_network_managed ? 1 : 0

  domain = "vpc"
  tags   = { Name = "${var.project_name}-dr-cp-nat-eip" }
}

resource "aws_nat_gateway" "cp" {
  count = local.cp_network_managed ? 1 : 0

  allocation_id = aws_eip.cp_nat[0].id
  subnet_id     = aws_subnet.cp_public[0].id
  tags          = { Name = "${var.project_name}-dr-cp-nat" }

  depends_on = [aws_internet_gateway.cp]
}

resource "aws_route_table" "cp_public" {
  count = local.cp_network_managed ? 1 : 0

  vpc_id = aws_vpc.cp[0].id

  route {
    cidr_block = "0.0.0.0/0"
    gateway_id = aws_internet_gateway.cp[0].id
  }

  tags = { Name = "${var.project_name}-dr-cp-public-rt" }
}

resource "aws_route_table_association" "cp_public" {
  count = local.cp_network_managed ? 2 : 0

  subnet_id      = aws_subnet.cp_public[count.index].id
  route_table_id = aws_route_table.cp_public[0].id
}

resource "aws_route_table" "cp_private" {
  count = local.cp_network_managed ? 1 : 0

  vpc_id = aws_vpc.cp[0].id

  route {
    cidr_block     = "0.0.0.0/0"
    nat_gateway_id = aws_nat_gateway.cp[0].id
  }

  tags = { Name = "${var.project_name}-dr-cp-private-rt" }
}

resource "aws_route_table_association" "cp_private" {
  count = local.cp_network_managed ? 2 : 0

  subnet_id      = aws_subnet.cp_private[count.index].id
  route_table_id = aws_route_table.cp_private[0].id
}
